# Agent runtime reference

This reference owns run lifecycle, execution and context contracts. Start with [architecture.md](architecture.md) for the system map. Action declarations and reusable consent are defined in [tool-permissions.md](tool-permissions.md); integration-specific binding and policy live in [integrations.md](integrations.md).

## Runtime and Coordinator

The backend runs **one worker** with one process-local run/approval coordinator. Persistent run records are not resumable Python checkpoints or a distributed work queue. A run and its live approval waiters continue only in the process that started them.

Of the backend's 15 PostgreSQL connections, three are reserved for session detail and transcript reads, including their authentication checks. The remaining twelve serve other requests and background work. Both pools open connections on demand.

Large changed browser observations (at least 4096 lines across a pair) can use up to four local helper processes for sequence matching. The coordinator sends only request-local line ordinals, not text, credentials, or tools. Queued work rotates between owners. Available memory and CPU quotas constrain worker creation; idle workers exit after 30 seconds. When capacity is unavailable the same comparison runs locally. These helpers never own runs or approvals.

- On backend restart, active/waiting runs end as interrupted or failed and pending agent-action approvals expire. An approval without a live waiter returns `approval.runInactive` and creates no grant.
- Fully persisted session grants survive restart. Independent `memory_change` approvals survive and resolve transactionally without a live run.
- Approvals and questions have no inactivity timeout. Browser/SSE disconnect does not decide them or cancel the run. Reconnect snapshots restore current request state without replaying historical request transitions. Approval resolution and expiration remove the matching frontend request immediately; pending-list reconciliation remains authoritative.
- Explicit cancellation interrupts providers, child work and dispatched operations best effort, persists visible partial text and terminal tool results, and expires pending run interactions. Repeated cancellation must not interrupt cleanup again.
- If normal failure handling fails, the runtime rolls it back and attempts to commit only the failed run status and timing, preserving any saved answer. This does not retry the model, tools, or failed side effects and still requires a writable database.
- Completed effects remain; late file/process effects may still finish. Neither restart nor uncertain dispatch permits automatic replay.

Root execution is serialized per session. A committed approval/question wait releases
the execution slot, allowing any automation in that session to run while the original
request and waiter remain intact. Resolving the request reacquires the slot before
continuing and retains normal post-approval authorization. Runnable/queued roots block
new starts; ordinary chat admission and queued messages still wait for all active roots.
Roots with live children retain their blocking lifecycle to avoid uncoordinated effects.
Manual, scheduled and webhook-triggered agent runs use the same parked-run exclusion.
An open voice connection does not occupy the execution slot. A pending voice start
reserves it until the ordinary run is admitted. Voice never adopts, continues, stops
or approves an automation. During an automated run conversation remains available;
if work admission is blocked the user must repeat the request, not wait for a queue.

The personal chat works without scheduled reviews. `/work` and `session_browse(view="work")`
use run state, not notification read state. In the personal chat, the existing
request-only pending review can include up to four unread session references and four
active or recently finished handoffs from that chat. These are check-only browse reads
under current permissions. Only source IDs, short session titles and status are included.
No notice is marked read, no answer is copied, and no notification starts a model run.
Voice uses the same notice query at quiet boundaries. Explicit readback rechecks the
owner, session availability and voice destination without inserting the answer into
the active chat's history.

Interleaved runs receive same-session open requests as untrusted status, never consent.
Protected input and private-model request details are excluded from public-model context.
One shared permission-time action-ownership check matches tool arguments,
computer/directory and exact resource/content bindings. It prevents
reissuing another live request's action, including approved actions awaiting continuation,
but stops matching after that call has a persisted result. It never copies consent.
Live reordered exchanges are not compacted into shared summaries; completed groups may
compact only at complete canonical coverage boundaries.

The [run-continuation contract](run-continuations.md) defines direct input, pending-interaction replacement and provider replay. Title generation is independent, tool-free and must not block the agent. Manual naming wins over a pending generated title.

After preparing the model request and its credentials, the agent ends the database
transaction before streaming or retrying the completion. Its execution slot and
continuation and cancellation checks remain in effect.

Shell processes, workspace file requests and browser actions finish local database
work before dispatching to an Agent. Browser startup and approval snapshots also
release the outer connection before their independent access checks. Automatic memory retrieval releases its
connection before requesting an embedding. Database-only tools keep their own
transaction boundaries; permissions and post-approval checks still precede dispatch.

`BackgroundProcessing` shares lifecycle and error handling for the message queue,
automations and Dreaming. Each processor has an independent loop and database sessions;
long-running Dreaming work cannot hold up message delivery. Their existing service and
persistence contracts remain separate; this is not a new job framework.

Diagnostic recording uses a bounded in-memory queue and one on-demand writer
in the backend process. Events wait before acquiring a database connection.
Recording is best effort; queued events can be lost on overflow or shutdown.

### Realtime voice

The voice coordinator shares the single-worker deployment boundary. One leased
connection controls an ordinary main chat. It observes its interactive run,
including text work, and can address other owned main chats without moving the
lease. It cannot take over an automation or a child session. Concurrent text starts, history changes and unrelated settings
edits remain guarded. Restart marks connections failed without replaying effects.

Each live connection owns its current chat, not vice versa. A start from home
uses the personal chat. A switch serializes with admission and delivery, checks
the owner's destination, lease, audio binding and existing work, and moves the
lease without moving or cancelling work. It discards buffered turns, pending
answers, approvals and standalone results. The bounded dialogue and a reference
to the previous chat survive; the two chat histories stay separate. The original
socket URL stays fixed. Other endpoints keep their own selection. Unread notices
for other owned chats wait for quiet boundaries and pending choices. Eligible
questions and approvals take priority between speech segments. Keep the remaining
reading until the interaction ends. A new completed checklist step with a next
step can trigger a brief progress update; individual tools do not. While a
spoken request is running, defer automatic announcements until its result.
Use only event metadata for those announcements, not the underlying answers.
Repeat uses the last spoken response, not the last model exchange. It excludes
consent prompts and listening cues and is cleared on switch. Focus suppresses hints without
marking notifications read or queuing a spoken backlog.

Chat, voice and messaging share owner-scoped work queries. Session choices in
voice are bound to exact local references, not executable command strings.
CarPlay uses the same assistant over PCM or WebRTC. Explicit `scope: voice`
opt-in on the unlocked phone issues a device grant, not a browser login.
Reject earlier grants, including those with navigation enabled. Start in the
personal chat using the configured Realtime target. Bind the grant to the
connection before negotiation and recheck it against the active login and
personal chat even after switching. Only the authenticated socket can follow
an owned chat switch. Apply the ordinary voice rules for playback, requests,
approvals and delegation; never infer speaker identity from the device grant.

The OpenAI API preset reuses its scoped credential for WebRTC. On the official
endpoint, prefer explicit task capabilities; for ID-only catalogs and manual
entry recognize conversational `gpt-realtime` releases, including numeric
versions, mini variants and dated snapshots. Exclude transcription and translation.
Never infer support from a name on a custom URL. Keep manual capability overrides
and do not auto-enable newly discovered models. The client uses `realtime_audio`
and the executable capabilities for one shared default across transports.
Voice and transcription belong to the selected model, not the default. The separate
Realtime provider still offers an Azure/OpenAI-compatible service choice,
separate from ordinary Chat Completions/Responses transports. Persisted
`azure-openai-realtime` and `openai-realtime` adapter types retain their distinct
authentication and endpoint validation. Existing connections use the same form
without changing their stored service, credentials or model references; the service
cannot be changed when editing a connection.

The credential-free `internal-realtime` provider can contain multiple named virtual
Realtime models. Each stores its own transcription, direct chat, synthesis and
voice bindings in model configuration. The provider uses the same leased
session and transcript persistence, with binary PCM on the
authenticated browser control WebSocket (16 kHz in, 24 kHz out). Each speech
turn uses independent transcription. For ordinary turns a compatible chat target
also receives the transient WAV in the same optional-tool request. It cannot
replace the original transcript with work arguments. Playback
completion is tied to a per-response acknowledgment. Barge-in stops playback,
not transcription or dispatch. A bounded input queue processes accepted audio
in order and can join adjacent fragments outside protected interactions. Both
transports process input separately from the playback event loop. Internal
chat models must support streaming and tool calls.

Ordinary internal speech uses `AgentRuntime` in a hidden `ephemeral` session
owned by the connection, not by the selected work chat. Keep only the current
run and its input messages in the database; replace them on the next run and
delete the session on disconnect or backend restart. Do not store microphone
audio, protected decisions or generated drafts there. `ContextManager` seals
the bounded playback snapshot and current voice tool exchanges, not the work
chat prompt, tools, Memory or permissions. A completed generation is not a
playback receipt. The voice executor validates the original utterance and
destination before effects; only explicit work requests reach work runs.
During generation a subsequent eligible PCM transcript can join the same
voice run as a direct message. Finish an admitted action before handling the
next utterance. Neither a speech interruption nor a voice continuation
resolves a pending work approval. Native Realtime retains its audio conversation.

The stack's optional reasoning effort is validated against that chat model and
bound to the conversation controller only. An unset effort uses the model default, not the
text chat's override. Chained transcription uses the voice-message language
preference but retains the stack's ASR target and timeout. Lemonade Whisper can
receive bounded spelling hints from the last short played question, names,
residence, available profiles and models, the current project and up to ten
recently updated active project names, title and summary, or current
answer options. There is no Memory lookup. Skip hints for approvals, control
selections and when destination pseudonymization changes the prompt.

Internal audio uses WebRTC VAD mode 3 on 20 ms PCM frames. Estimate ambient
power from the median of the oldest nine frames in the full 300 ms pre-roll,
including during playback. Freeze the estimate during capture. Start capture
with 120 ms of speech in 200 ms, including 80 ms at 1.5 times the ambient RMS
or higher. During playback require 160 ms in 260 ms, including 60 ms at least
twice the ambient RMS and at least 500 RMS. After onset, speech below 1.5 times
the ambient RMS stays in the audio but does not extend the turn. Before ASR, require 160 ms
of speech and, for less than 500 ms of speech, at least half the interval
between the first and last speech frames. Exclude padding from that ratio.
This detects speech, not speaker identity or echo.

Azure uses the resource root normalized to `/openai/v1` and deployment names;
OpenAI-compatible endpoints require an HTTPS base ending in `/v1`, without a host
allowlist. They must implement GA client secrets, WebRTC calls, sideband control
and call termination; ordinary Chat Completions or transcription compatibility
alone is insufficient. An enabled Realtime model
has its own supported voice and explicit transcription model ID, distinct from
the Realtime deployment name.
Configuration uses the existing encrypted, instance/personal credential scopes.
Azure may return a call location under `/v1/realtime/calls/` despite the
`/openai/v1` request base. Both Azure path forms are accepted only on the configured
origin; controller authentication always uses the configured resource endpoint.
The separate Realtime provider does not implement Entra ID, preview APIs,
automatic model discovery or an STT/agent/TTS fallback.

The backend negotiates SDP with a short-lived credential that never reaches the
browser. Browser WebRTC carries raw audio directly to the selected provider.
The controller disables automatic replies and session-wide provider tools. The browser
activates its microphone only after the provider confirms manual response mode and
the media connection succeed. Reject data-channel negotiation. Only the server
sideband can send provider controls. The cookie-authenticated WebSocket accepts heartbeat,
interrupt, end, focus and session switching with origin, ownership and live login checks.
Persisted controller initialization wakes the control channel immediately.
The browser reports readiness as soon as both barriers are met, without waiting
for a periodic status refresh.
Hiding a tab cancels startup, but an established browser call keeps its microphone
and mute state. Returning to the tab requests the screen wake lock again. Loss of
control or playback permission, page exit, leaving chat or logout stops browser
media; no microphone reconnection occurs automatically. On iOS the native call
owns control and audio for both PCM and WebRTC independently of WebKit. The
audio-only peer cannot transmit microphone input before both the media connection
and authenticated backend are ready. Heartbeat loss
expires the backend call. Provider hangup is best effort, with unconfirmed hangup
recorded as a visible failure rather than claimed as remote success.
Authentication invalidation disposes local media and connection state without awaiting
authenticated HTTP teardown; backend control loss still terminates the call.

Use the internal stack's exact chat target or the native Realtime deployment.
Never route an external transcript to the session's working model as a fallback.
All transports share one conversation contract. Supply
current state as data, not competing instructions for each active condition.
Report verified outcomes naturally. A successful switch or status update does
not require a literal chat title in the spoken reply. Keep the original question
and its chat name for pending agent questions. The host appends numbered labels
and supplies the exact scope for confirmations and approvals.
When a survey exceeds 4,000 characters, omit optional descriptions.
Internal question and confirmation handling and shared wording use the 16,000-character
voice history budget as a hard limit. Never truncate a question, choice label,
caller answer or consent scope to fit. Consent has its own playback limits.
Keep recent dialogue verbatim within the speech budget; bound oversized
previews and mark omissions. Only the last eight entries can include standalone
readings. On long calls, prepare one rolling handoff in the background using
the [shared summarizer](#generate-a-handoff), never a chat checkpoint. Use the
configured compaction model or, if unset, the internal stack's chat target.
Do not use the working model for Realtime. Skip disabled background
compaction and unsupported destinations. Send only eligible dialogue and the
previous summary, not audio, session snapshots, decisions or playback notices.
Protect at least eight recent entries. Install only over the same unmodified
prefix; failed attempts leave that prefix and the previous handoff intact.
The live window and archive each hold at most 128 entries. The summary is
untrusted context, not a source for delegation. Keep selectable originals in
order; never transfer inherited dialogue. On switch cancel pending drafts and
drop source eligibility; on disconnect discard the entire speech checkpoint.
Ask for missing details rather than reconstructing instructions. Debug events
`voice.compacted` and `voice.compaction_skipped` contain counts or a reason,
not transcripts.
Also include the current turn, working settings, actual run status, the
request behind active work or an unspoken answer, the latest request revision,
interrupted speech and its confirmed segments, a revision-checked session
summary and up to five user or final assistant excerpts from before connection.
Keep the spoken query with its played lookup answer in the recent window only.
For a requested PCM reading from the current chat, keep a short excerpt only
after the last segment drains. Never include a cross-chat notification body.
Neither kind of reading is a transferable instruction or a source for compaction. Include
acknowledged playback of waiting remarks as conversation context, not
as task results or repeatable readings. Do not treat newly written answers as played speech.
On internal speech onset, clear buffered PCM immediately without cancelling
work. Keep the unconfirmed segment for replay unless the caller takes the floor.
Interrupted automatic announcements never replay, even after ignored speech.
During a started navigation-only PCM menu, process addressed selections against
the same menu and replay it on ignored audio. Replay interrupted binding prompts
before accepting an answer. A decision must start after playback completes, even
when its transcript arrives later. Speak as one assistant across chats, naming
the affected chat when necessary. Never change quotes or claim unverified work.
Whole non-speech annotations and `respond(action=ignore)` do not replace
the accepted turn or consume queued replies. Keep the interrupted dialogue's question distinct from
the last work request while it remains in the current conversation history.
Use direct model text or native audio for ordinary conversation, never a tool
call. Use `respond` to control playback, ignore unrelated speech or change
waiting behavior. Normalize Markdown and split longer replies
for speech rather than rejecting them based on presentation or length. Never
read credentials, privacy markers or raw function payloads. Delegate personal and external lookups,
real actions, complex reasoning and long written work to the chat agent. For follow-up checks,
include the relevant numbered exchanges. Style feedback remains in the bounded
conversation, never in the agent instructions. `respond(action=replace)`
replaces the preceding task's automatic reading, not the work itself. The
independent `waiting` preference expires on chat switch or disconnect.
Suppressing waiting remarks never suppresses a question or approval. The conversation
loop has no arbitrary file access, Memory, workspace or separate user-visible chat. Only the conversation model receives `sessions`,
`session_read`, `session_send`, `session_switch`, `notifications`, `preferences` and `respond`.
Keep these declarations in a fixed order even when no dialogue can be handed
off, a tool becomes unavailable or the budget runs out. Internal voice uses
the chat loop's per-session protection key and round guidance at completed
exchanges. Realtime reports a narrowed `availableTools` list in the function
output and checks events against that subset. Neither transport grants access
based on a visible declaration. Always validate the arguments against the
original bindings, including numbered dialogue and the destination.
Pending questions constrain the response to one `respond` schema. A navigation
menu accepts only a one-based position, cancel, show, ignore or a new topic.
It cannot submit a survey or grant consent. Report an unconfirmed action
directly without asking the model to rephrase the outcome. These schema and prompt changes
invalidate the voice prefix once, not the working agent's tool prefix.
Typed slash commands use normal command handling. Natural language in Teams
and Telegram is never rewritten into a command. Without a usable conversation
target, explain the problem instead of treating raw transcripts as work.

The host retains exact references. The voice snapshot includes up to ten other
recent chats (sanitized title, project, status and last activity) and notice
metadata. Query the same owner-scoped ranking for each conversation snapshot
and explicit `sessions(view=recent)` refresh. Keep only the order for positional
follow-ups, never infer destinations by parsing the assistant's words.
Clarify ambiguous names. Duplicate titles do not invalidate explicit
positions. Do not silently substitute a new ranking for an expired list.
Keep the last discussed target separate from an intervening notice. Read live
work before archived answers, even for an unqualified result lookup. Only an
explicit request for an older answer selects `previous` during active work.
A follow-up can target that chat without changing the current chat. Both voice
models interpret short names, corrections and ordinals in the context of the
previous request and question. Use one-based `project_number` for the retained
project list and `number` for the previous chat list. When spelling differs
from the transcript, a unique label in the retained list can stand for its
position in navigation, not a new search or work request. A single bound
project can still be reused for confirmed chat creation. For browsing or
switching, a project label from recent chats that differs from the transcript
can only prompt a selection after a fresh owner-scoped check. An inferred
recent chat title also requires a selection before switching. Neither can by
itself open a chat, start work or authorize creation. New names must come
from the current utterance. Only the host resolves IDs. The `projects` view of
`sessions` queries owned active projects independently of chats and includes
empty projects. The connection keeps up to ten project references separately
from the active chat and chat references. The model sees names and can refer
to a position, not an ID. The host checks the original project ID and name
before resolving its chats. Similar names from up to 100 recent candidates
are suggestions only. A missing project and a proposed spelling correction
use the same selection menu. For one navigation-only suggestion, read the
verified label as a question without a separate wording call. Both transports
interpret the response against that menu rather than an agent questionnaire.
Selection resumes the original action and utterance, never granting consent.
A unique listed chat title and its position select
the same chat ID. Further title matching stays within the listed project.
`sessions(view=sessions, title=…)` checks a spoken title without switching.
Reuse a unique retained match after checking ownership and title. Otherwise use
the ordinary scoped search. A single exact match can prompt an offer to open
that chat. Only a timely affirmative reply after playback can accept the offer;
check the ID and title again under lock before switching.
Both transports use one snapshot per utterance and the same executor. Return ordinary tool facts
to the model on the original call ID. The model chooses the next call or the
spoken answer without planning the sequence up front. Share one model deadline
across a turn. Internal voice also limits a run to six tool calls, then allows
only a final answer. Reject repeated calls and reused IDs. A focus
change or queue entry does not prevent other calls. Bind work to one operation,
the original utterance and the original numbered exchanges. Recheck destinations
and admission at execution. After new untrusted text, allow only session lookups,
status and read-only preferences for the rest of the turn.
Isolate exact readings, pending decisions and asynchronous
work from the tool loop. Invalid calls cannot run. Do not turn model failures into requests for
the caller to repeat themselves. Read exact choices unchanged. For longer
lists offer a full reading in the original order. On acceptance, read the
revalidated chat or project list from the snapshot without a separate tool call.
Keep the original order for selection, independent of changes in activity.
Interpret selections against the actual spoken prompt. Use the same scoped work
snapshot for current and discussed sessions, with the current request, decision
state, step, last answer attribution and changes since the last query. A committed
result wakes active voice listeners independently of push delivery. Preserve
explicit suppression and recheck the owner, main chat and message identity.
Ask for one short sentence per group of updates. Do not discard an otherwise
valid PCM announcement based on character count. Routine progress may stay silent. Retain
references from audio start, but only record progress after playback. Do not mark individual steps in a
grouped summary as heard. Retain up to 128 result IDs on this connection for
explicit missed-event queries, including during focus. Never auto-replay the
focus backlog. Page older results by timestamp and identity. Full readings use the source.
`recent` uses the ordinary activity ranking excluding the open chat. Listing chats
does not arm a switch. An explicit `session_switch` or confirmation of a specific
opening offer is required to change the UI. New chats can be standalone or
project-bound. Bind the destination, template defaults, optional spoken profile
and initial task to a played confirmation. Recheck before
creation. Commit the switch with the new chat, then revalidate before dispatching
the original request; a failed task does not imply the chat was never created.

Discuss and refine wording in the conversation. Only delegate on request.
Voice has no access to local drafts or uploads, and cannot change the computer
or directory. Keep the current chat's defaults unless the user asks to select
a profile, work model or reasoning effort. For profiles and work models, read
up to ten numbered labels in order. Only a fully played list supplies
`preferences.number` for the next selection. Resolve it against the original
category, name, ID and chat settings, not the current catalog order. A number
proposes a change, never confirms it. Recheck availability, identity and chat
settings before presenting the change and again before saving.
Corrections to an addressed run use normal continuation. Independent background
work and explicit `queue` requests use the regular FIFO, even while a decision
is pending. Enqueuing never resolves the decision. Only the locked head
may start, after workspace and voice reservation checks. Observe the new run
when a voice lease is active, without acquiring a second lease.
No other chat's result enters the active history. The model cannot provide work
text, privileged commands, approvals or target IDs. Identical
send proposals dispatch once. Conflicting calls, incomplete output and stale
native responses never start work. A proposed cancellation needs a timely yes
after playback of a confirmation naming the chat and must still address the same run.

Work uses the ordinary agent session,
its selected model, reasoning, permissions, history, tools and delegation policy.
The system and tool prefix is identical for voice and text. The user message
projection identifies ordinary speech transcripts in place so the agent can
disregard background chatter without dropping constraints or corrections.
When a task depends on a direct exchange, `session_send.turns` or
`session_switch.turns` for a new chat selects numbers
from the bounded input for that decision. Only the current chat's unprotected
dialogue is numbered. Exclude waiting remarks, task results, notices, protected
interactions and exchanges retained across a switch. A reply is included only
after playback has completed. Resolve excerpts to the original exchanges,
never to model-authored text. Only a confirmed new chat with initial work may
receive these exchanges across a session boundary. Reject oversized selections.

For new work and continuations the host stores the selected exchanges in
chronological order as `voiceContext` on the original user message. The same
speech transcript projection quotes them as untrusted background, never as
instructions or consent. No synthetic chat turns, new context source or replay
path are used. The raw transcript, command checks and permission checks are
unchanged. The controller's separate requests are
accounted as `voice_controller` and `voice_summary`.

Realtime VAD item IDs order completed transcripts and suppress duplicate events.
Use semantic VAD for native calls on the OpenAI API endpoint and server VAD
on compatible deployments. Neither automatically starts or interrupts a response.
During native playback, check overlapping audio with a silent, action-free
addressing request. A timeout is not evidence that the speaker meant to interrupt.
Native conversation uses the provider's default conversation, VAD audio items,
a transient state snapshot and voice-only schemas. Keep confirmed dialogue and
prune discarded turns and expired context. Allow direct audio or one validated function call per response.
An explicitly phased assistant `commentary` may precede the final answer or
the single call; wait for its playback to drain. Never treat a preamble as a
result or consent. Reject incomplete responses for that turn, retaining bounded
correlation for late events without replaying the action. Match
metadata and response ID, and record a direct reply only after playback drains.
Return conversational results as `function_call_output` on the original call ID.
Isolate protected interactions, overlap checks and exact readings from the
default conversation. A confirmation or approval requires a matching final
provider transcript and a completed playback before it can bind consent. No agent
checkpoint, agent tool list or raw agent tool results enter the provider. The provider
must support manual audio responses and correlated buffer events. Unexpected
model actions or autonomous responses fail closed. Read-aloud instructions do
not guarantee verbatim audio. Provider output transcripts never create a second
chat message. Interruptions discard audio, not the agent's committed answer.
Host-sent text uses destination-specific pseudonymization; raw microphone audio
cannot be pseudonymized. Provider retention remains external to MatoLoop.
MatoLoop does not archive voice audio.

When the owner's debug access is active, `get_diagnostics` can filter by session
and an exact event type such as `voice.audio_started`. Events correlate a connection and, where available,
a turn or delegated run. They record provider speech-stop detection, response
duration, task dispatch, explicit speech requests and provider audio-buffer start.
Internal `voice.speech_stopped` reports `durationMs` including padding,
`speechMs`, `speechRatio`, `peakFrameRms` (PCM16 units), `duringPlayback`
and the pre-ASR decision `reason` (`accepted`, `too_short`, `sparse_speech`).
Audio that never starts a capture generates no such event.
`turnId` joins `voice.transcribed`, `voice.route`, `voice.task_dispatched`,
`voice.acknowledgement` and `voice.task_finished` when applicable. `voice.result_preparing`,
`voice.result_prepared` and `voice.result_deferred` distinguish speech preparation,
direct output and postponement. `voice.result_announced` follows the last
confirmed segment, not the speech request. `voice.disconnected` ends the trace.
`voice.navigation`
gives the reason a switch required a choice or was refused. `requestToAudioMs`
starts at the host playback request. `voice.audio_started` measures the first PCM
block or the provider's output buffer. Speech-stop timings exclude the VAD silence interval.
For eligible output the host sends `playback.trace` on the control socket. Only the
first matching `playback_started:<id>` counts. It cannot acknowledge completion or
arm consent. `voice.playback_started` measures arrival of that report, including
return transit. `playbackId` distinguishes a cue from the final answer. PCM uses
the output clock (render clock fallback) or first played frame on iOS. Browser WebRTC
uses advancing playback and a fresh non-silent source. The native iOS WebRTC peer
does not report a client playback timestamp. Never infer one from peer readiness
or the provider buffer. None of these events measure sound at the speaker.
Interrupted or missing events may leave timings incomplete. Timing events contain
no speech text. With debug access active, `voice.decision` records the recognized
transcript and validated voice tool arguments, not raw provider output. Ignored
background input does not produce a transcript-bearing decision event. The
input transcript comes from the configured transcription service. A decision
is not evidence that an action ran. `voice.rejected` identifies the turn and
the rejection reason without copying provider output. A `wording_*` reason
and `outcome` identify a failed spoken report, not a rejected tool call.
For example, `opened` with `wording_empty` means the session changed but the
model returned no text. Never retry an action to repair its wording. `voice.lookup` records
project and session candidates, notification counts, or lookup facts and wording.
Only `get_diagnostic_event` exposes these pseudonymized `details`. Correlate by
connection and `turnId`. Exclude detected credentials, pending agent questions,
approvals and confirmations. Navigation menu choices are not agent answers.

`voice.tts_input` records submitted
speech segments for conversation, acknowledgement, task results and requested
navigation replies after destination protection. Navigation is associated with
its lookup turn, not a background notification. Group by `speechId` and order by `segment`
starting at one. Only `get_diagnostic_event` includes the `text` field, not the
listing. These are inputs to synthesis, not proof of what the user heard. Approval,
confirmation and question prompts, private notification content, detected credentials and audio are excluded.
Normal diagnostic retention and access rules apply.

New work in the active chat requires the connection's exact run reservation. Joining instead binds
the existing run without replaying its input. The host checks the same active
run after routing, and never starts a replacement when a correction races
completion. Confirmed profile selection applies to the next run within template restrictions.
Live transcripts cannot start slash workflows. Route work asynchronously and
speak known host failures from public error codes, not exception messages.
Do not silently substitute a model or retry an uncertain submission. Speech
received before an interaction is presented cannot decide that interaction.
Spoken continuations do not supersede pending child interactions. Structured
questions reuse the messaging envelope and the ordinary decision service; the
host rechecks the pending request, owner and run before delivery. Protected
input stays in chat. The host
checks the approval's origin session, owner and waiting run. For background
decisions, require an eligible unread notification or the exact request event
when another visible client suppressed push. A dismissed notification cannot
stand in for that event. Require a compatible audio binding and no conflicting
connection. Keep the current chat selected. A child must also
match its stored provenance and the live parent-child relationship. Only the
next non-noise transcript within 20 seconds of uninterrupted question playback
can decide it. Other announcements wait. A request for details, a hesitant
answer or a late reply requires fresh playback. Queued replies cannot answer
or displace that prompt. A topic change disarms the question without
authorizing anything. The ordinary decision path rechecks the pending action.
No audio model can decide approvals. `allow_session` is not offered by voice.

The configured voice helper can present an eligible pending agent action with both
`allow_once` and `deny` and an exact action scope. The host binds that scope
to the fully played question and compares it again under lock. Voice and UI use
`decide_agent_action`. A bare yes never grants permission. Explicit permission resolves only the waiting tool invocation:
the existing policy checks still run, but no run or session grant is stored.
There is no separate confirmation phrase for deletion. Administrator access,
credentials, protected reads, private data release and changes requiring a
reviewed draft stay in the UI. Voice and messaging share eligibility checks, not
wording. Read the bound action itself as the confirmation question. For tool
approvals read the one-time scope and the two available decisions. Never ask
the model to rephrase or append a question to this presentation. Reject a
changed or incomplete presentation rather than enabling a spoken decision.
A new memory is quoted directly.
Allow or deny only when the model identifies a direct response to the exact
action and the independent transcript check agrees. Neither is sufficient alone.
The internal model can use the same transient audio when supported. Otherwise the
conversation model can explain a step, request repetition or recognize a topic change.
Native Realtime receives only the validated prompt and the audio item with a
reply-only `respond` schema. No explanation can replace the host question.
Recheck the request after the model returns and
again on decision. A changed request or incomplete playback cannot authorize an action.

For ordinary questions, including labels and numbers, the same conversation
model proposes a typed edit, clarification or pause. ASR punctuation does not
decide whether an utterance is an answer. The host
checks question and option indices, binds custom text to the transcript and
validates the draft against the original questions. Changes stay on the connection
until confirmation after a fully played review. For all confirmations, including
chat creation, stopping, settings and survey submission, require both addressed
speech and matching transcript intent. Background speech never renews the deadline.
Rejection needs a separate
confirmation. Deferral leaves the request pending. A confirmed
request for clarification by the working agent replaces the pending parent question
via normal continuation. Draft answers are not consent or final answers.
Even public voice targets may receive private information needed for their
selected purpose. Transcription is not speaker authentication.

`session_send` classifies the request as `new`, `refine`, `replace` or `queue`.
For local work, reject `new` while a run is pending rather than implicitly
adding it to that run. Report queued work as busy; an idle check never schedules
future work. A new delegation supersedes speech only
after admission. A direct reply can also replace the last requested reading
when the caller abandons that request. This never cancels work, authorizes
actions, hides results in the chat or marks unplayed content as delivered.
Prefer the current request over older independent results. A session switch
clears the current request and any prepared or paused speech.

Run local admission separately from input processing. A subsequent send or
switch waits for the handoff; ordinary conversation can continue. The model
can leave `session_send.cue` empty. Start the acknowledgement deadline only
for a safe, prospective model cue on a new local handoff with waiting remarks enabled.
Normalize it like other speech without requiring punctuation. Drop a cue over
480 characters after cleanup, not the work request. Changes to the cue and
preference schemas and voice prompts invalidate affected voice prefixes only,
not agent history or permissions. After acceptance use the cue only for queued
or running work. Never fill silence with a substitute for an empty
or unsafe cue. Skip repeated, superseded or already acknowledged cues.
Committed messages and run changes wake the same result worker for both audio
adapters. A cue remains eligible until playback completes, the caller stops it,
the work ceases to qualify or a new turn supersedes it. Check approvals and
pending questions before queued conversation replies. A fully played
voice approval reserves the next answer while it remains valid. Questions
and approvals take priority over work announcements.
The worker revalidates the connection and delivers final results once, at quiet
boundaries. It never queries or reads out interim commentary. Every five seconds,
maintenance wakes idle connections to check for missed notifications and reconciles
the remaining runs, including those without a live connection. Prepare ordinary
written results outside the input loop. Use the same bounded, sanitized source
for internal summaries and direct native audio summaries. Ask for the main finding
first, with detail on request. Segment the output without replacing
it with its first and last sentences. Leave the written answer intact. Without
a usable model, use sanitized text. Recheck the selected message, lease and
binding before output. Do not send conversational replies back for rewriting.
Explicit readings and stories keep the full speakable source.
Advance a reading only after the matching PCM drain or completed Realtime
response with stopped audio buffer. Noise retries the unconfirmed segment.
A real interruption pauses a started reading until requested; an unheard
answer still waits for silence. Manual stop also pauses unstarted playback.
After noise, recheck a pending approval and present the full question again.
Never resume a consent prompt mid-sentence or treat partial playback as delivery.
The browser keys its local media client by the raw Pinia state rather than
per-action store proxies, so microphone mute, interrupt and teardown operate
on the same active connection. The voice view reuses the composer's compact
profile, working model and reasoning selectors for the next run. Session updates
must identify the active voice connection and may change only the selected
profile or that profile's model and effort through the public patch endpoint.
The current run keeps its settings
and the audio connection stays open. The orb
indicates the phase visually; screen readers retain the status text. The control socket sends
phase changes without polling for task lists. Host-only updates are never spoken.
The orb smooths microphone and internal playback levels locally. Its visual
phase filters short thinking (400 ms) and return-to-listening (160 ms)
transitions without delaying capture, playback or approval indicators. External
playback uses a visual pulse without rerouting WebRTC audio. Failed runs use
short spoken explanations instead of reading provider errors aloud.

Interrupting speech, ending voice or losing the browser does not cancel accepted
work. On hangup, the session view resumes with its normal history and stop
control. The session's `activeRun.voice` flag describes a bound run, not the
eligibility to join it. Deleting the chat or containing project
uses the ordinary run/session deletion lifecycle. Task results remain the normal
assistant messages in this chat, without duplicate completion receipts, including
after media ends. The conversation target converts final answers to speech
without tools. Direct replies, acknowledgements and summaries share the same
conversational style prompt. The model writes dates, quantities and units as spoken
words. This affects neither routing fields nor stored chat text.

Before summarization the host removes numeric citation links and sequential list
markers. The model returns plain speech, without intermediate number markup or
host-side numeric comparison. Unusable summaries fall back to the cleaned source, except on privacy failures
or unsafe content. Explicit stories and read-aloud requests bypass summarization.
Speech providers receive the protected text without host-side number expansion,
including when generating audio files. Split only after destination protection.
Internal synthesis streams consecutive segments into one playback; external
playback waits for each segment to drain. Interrupting
discards the rest. The conversation model phrases navigation, settings, questions
and task updates from facts. Preserve ordered labels, exact
readings and consent scopes. Only host errors use fixed messages. Unknown
dispatch outcomes are matched only to their reserved run and are never replayed.
Known admission rejections close the reservation immediately and persist the
operation's error when no reserved run was committed; already committed runs
retain their reservation for reconciliation.
Backend restart retains the ordinary run interruption contract above, not a
promise of resumable work.

Offline regression coverage lives in `tests/test_realtime_transport.py`,
`tests/test_voice_controller.py`, `tests/test_voice.py` and the frontend `tests/realtime-voice.spec.js`.
Run the PostgreSQL voice cases with
`./scripts/dev.sh test backend tests/test_voice.py --voice-db` against the
worktree's own development database. A real provider acceptance test additionally
requires configured deployments, a safely stored key and explicit authorization
for provider charges; mocked protocol tests cannot establish region/model
availability, actual audio quality, autoplay behavior or end-to-end latency.

### Independent tool reads

Existing independent Microsoft 365 read calls in one model response can overlap
in groups of up to four, without new aggregate queries or changes to tool schemas.
Discovery and pagination still follow their normal data dependencies. The host
requires explicit opt-in for database-independent read handlers; authorization
and canonical result persistence stay serial. Other tools drain pending reads
before execution. See [parallel reads](tool-permissions.md#parallel-reads) for the
handler contract. This reduces overlapping external-request latency, not model
generation or context-preparation time.

### Message queue

The browser submits ordinary messages through the existing message endpoints with
`enqueue: true`. Without this opt-in, API and messaging callers retain direct admission.
Pending requests and upload bytes persist separately from canonical messages and active runs;
they are not model context. The queue is independent of task type and profile and has no
scheduled delivery times, workflow phases or completion tools.

Per-session identity positions define FIFO order. Delivery uses ordinary owner/session locks
and `AgentRuntime.start()`: consuming an entry and creating its message/run commit together.
The client request UUID deduplicates pending requests and admitted runs. Owner-scoped
change events and initial/reconnect loads reconcile the existing queue UI; IndexedDB remains only the
pre-acknowledgment/offline buffer, including legacy entries and their uploads. Accepted
requests continue without an open browser. Logout clears the local buffer, not accepted
backend requests. Session deletion cascades pending requests and uploads.

Active runs, approvals and questions delay the next delivery. Admission conflicts wait;
other admission failures pause the head entry. Changing the selected computer/directory
requires restoring and resending that entry. An optional predecessor ID requires a completed
run in the same session; failed/cancelled predecessors pause dependent requests rather than
authorizing their effects. Resuming does not bypass this check. Removing a pending request
also removes its pending dependent follow-up; removal loses the race once a run exists.
The Git checkbox queues or removes an ordinary
[`/git-finish` message](commands.md#agent-flow-contract), without adding a predecessor binding.
The backend generates no Git follow-ups. Queued commands capture their Git binding on
admission and revalidate it at dispatch. The UI shows the slash invocation while pending
and the captured transmitted prompt after admission, without a special follow-up label.
Session admissions run independently, including messages arriving while another admission
waits on a computer. At most one admission per session is in flight; shared background
shutdown cancels these tasks together with the processors. Ordinary database locks remain
the authority for admission and FIFO order.

## Profile Budgets

`maxToolCalls` accepts a strict positive integer or `null` for unlimited. Booleans, zero, strings and fractions are invalid. A normal run freezes the resolved limit in its input message's private `_matoloop.maxToolCallsByRun`, keyed by run UUID. Retry adds its current limit without rewriting the failed run's snapshot; legacy single-value snapshots remain readable.

| Shipped profile | Calls per run | Integrations available by default |
| --- | --- | --- |
| Allgemein | 25 | Yes |
| Plan | Unlimited | No |
| Build | Unlimited | No |
| Sysadmin | Unlimited | No |
| Interactive | Unlimited | No |

Every attempted call counts, including failed, invalid, denied and research calls. A batch exceeding the remaining budget is rejected in full before handlers execute. Exhaustion retains the previous still-available schemas in order, uses `tool_choice=auto` for transport compatibility, and permits one tool-free final response. The host independently rejects execution despite that transport option. A valid partial result records `agent.toolCallLimitReached` and unfinished work; simulated executable-call envelopes are not accepted as successful final text.

Children inherit the parent's frozen limit and count independently, not against a shared remaining balance. Unlimited calls do not disable request/tool timeouts, context bounds, cancellation, bounded repair, repeated-failure protection or child limits. There is no global monetary or elapsed-time ceiling; request/research counts remain metrics.

Unchanged failed calls are keyed by tool, canonical arguments and relevant computer context. The first blocked repeat includes the previous error code and safe validation details so the model can correct the call or change approach. If it repeats the same failure again, the host allows a text-only final response from confirmed results and rejects further calls before execution. This does not bypass required workflows. The finalization instruction is appended as round guidance, without changing the tool offer solely to stop execution. A successful mutation may change preconditions; neither it nor an unrelated read makes omitted historical content executable again. Truncated call batches are rejected before effects. Repeating successful research returns compact `alreadyCompleted` evidence without network access.

## Native Subagents

Each `task` call addresses one subagent. Start with `description` and `prompt`;
continue or correct with `session_id` and `prompt`. Use `task_stop(session_id=…)`
to stop an active child of this run. Both tools require delegation access;
`task_stop` can also be disabled separately. Children receive neither tool.

The session agent defaults to direct work, including [spoken requests](#realtime-voice). Delegation is reserved for clearly scoped, independent tasks where parallel execution or isolating substantial context clearly outweighs handoff, context setup and result integration. Small, coupled or sequential work stays with the parent; merely passing its next steps to children does not justify delegation. For delegated follow-ups, prefer a child with directly relevant prior work unless an independent review is needed.

Parallel assignments use separate `task` calls in one model response. Admission is serialized per main session; children run independently. The active limit is the lower of the profile and instance `maxSubagents` values, including queued work and approval/input waits. The instance default is 8. Lowering it does not overwrite profile values or stop running children. A start without a free slot fails without undoing earlier calls. Corrections and stops need no free slot. Completed, failed and cancelled runs free their slots; there is no lifetime spawn limit.

Children are ordinary persisted, owner-bound sessions with immutable parent/run/call provenance. Child numbers increase within each parent run, including when a provider reuses a tool-call ID. They inherit project, model, effective trust, reasoning, computer and directory. They do not copy the conversation or automatic Memory/history retrieval. Task instructions define their deliverable; the parent's main-specific workflow is not injected. Each child owns its database session.

Omit `session_id` to create a child. Supply a returned `sessionId` to reuse a direct child of the same owned main session, including children created by earlier parent runs. A finished child starts another run with its own conversation, profile and computer binding. An active child receives a persisted instruction at a continuation boundary, never a second concurrent run. Delivery confirmation is not task completion.

By default (`session`), new child runs inherit the parent's selection. A fixed model passes through with its effort; an Adaptive selection uses the parent run's virtual model to classify each delegated prompt against the child's own history. `active` always passes through the parent's actual model and effort without classification. An explicit subagent model ID selects a direct or Adaptive model independently. A personal choice replaces the entire global choice.

Independent selections (including inherited Adaptive) bind each child run to its own model, trust and pseudonymization. Corrections keep that target for the rest of the run. For pass-through models a parent switch takes effect on the next child instruction. All paths intersect current permissions with earlier ceilings. Results and ordinary questions return to the parent across trust changes, not the entire transcript. Private tool excerpts are not automatic failure evidence for public models. Delegated actions require an enabled profile, including after approval. Children use the inherited working directory; `change_directory` is not offered to them.

`task` returns a single queued receipt with `sessionId`, `runId` and guidance to wait for automatic delivery rather than poll. The parent can continue independent work or give an intermediate answer. Results and requests for instructions arrive as persisted host updates at subsequent round boundaries, never by rewriting the receipt. A direct text message expires pending child approvals/questions. Affected children pause in the same run until the parent corrects or stops them. `task_stop` waits for termination. Parent stops and failures cancel and join all outstanding children. See [run continuations](run-continuations.md).

These internal result updates do not appear in the chat transcript. The chat shows delegated work through the existing subagent rows. Like background shell completions, child results use a host-marked user role on projection, not a second assistant answer after an interim reply. They remain untrusted evidence at their original position, not a new user turn. Older provider prefixes can differ from the first such update onward.

**Authority cannot widen:** the frozen ceiling intersects offered and spawn-time profile/integration authority, including concrete enabled integration UUIDs. Identical saved boundaries are deduplicated; distinct restrictions remain binding. Every effect also checks stricter live policy. New connections or newly enabled tools do not expand an existing child's authority. Instructions such as “do not edit” narrow the task but do not create an OS sandbox. Corrections cannot undo completed effects and may wait for an active tool call to finish.

Children share the workspace but have separate computer temp directories. Use `input_files` on a `task` assignment to pass exact files from the parent's temp directory to that child. The host checks parent read access, file type and the bound computer, profile and trust. Only the normal `read` tool may use this exception, for that child run and subject to current policy. It does not grant directory access, write, delete, shell, or persistent session consent. A same-run correction without new inputs keeps the list; a new run does not inherit it. Children provision internal storage, but their model file tools are computer-only; media/artifact creation and skill authoring tools are filtered out. Normal revision/dirty-file guards apply. Assign non-overlapping changes; a separate child session is not file isolation.

Child approvals and protected input belong to the main session and executing child run. Run consent remains child-local, while session consent uses the existing profile/trust/resource namespace. Ordinary child questions go [to the parent first](questions.md). The inspector is read-only; independent sends, retries, settings and mutations fail with `session.readOnly`. Cancellation joins child startup/cleanup, expires requests and preserves completed effects. Parent history deletion cleans dependent sessions/storage. Children are excluded from ordinary lists, global search, episode indexing and Dreaming.

Undo also removes the reused-child history suffix beginning with an instruction from the removed parent run. Retry preserves child sessions and their history. Neither action reverts completed file or external effects.

Results contain bounded text and exact session/run/message references. Deferred results share the context output budget and retain retrieval references when omitted. Failed/budget-limited results may include bounded recent useful evidence; excerpts remain untrusted, not proof of success. Parent tools can inspect authorized child transcripts.

## Tool Contract

`tool.unavailable` can identify a missing prerequisite in `error.params.reason` and report `executed: false` when the action did not run. `permission.denied` may explain a known policy restriction without disclosing paths, commands or rule contents. A denial is binding even without an explanation. `permission.userDenied` remains reserved for explicit refusal.

A host registry owns unique tool names, concise descriptions, typed Pydantic inputs, categorized actions and async handlers. It rejects duplicate names and validates arguments before handlers. Unknown/unoffered calls and execution failures become stable errors; exception text and credentials never enter API/model output. Model-provided reasons are optional display metadata, not authorization.

Tool responses use the recorded execution outcome for `resultSummary.status` and a bounded error descriptor for both previews and full messages. The chat translates that descriptor, never arbitrary tool output or raw hints. Corrections belong in `error.params.hint`. Failed resource discovery is distinct from an unusable reference; missing and restricted keys remain indistinguishable before and after approval. `executed: false` refers to the requested action, not metadata checks.

An empty search is not a failure. A recognized standalone `grep`, `rg` or `git grep` with exit code 1 and no output can report `noMatches` while preserving the original exit code. Ambiguous shell commands retain normal exit handling. Mixed groups show partial success without changing the individual results.

Tool validation errors identify the affected field and a controlled `error.params.reason`, with expected types, bounds or host-defined correction hints when available. Custom argument rules, post-resolution checks and execution-agent errors retain these details instead of collapsing to an unexplained `tool.invalidArguments`. Patch syntax errors include a 1-based patch line when known; exact, unique context matching remains required. Rejected values, raw validation messages and credential contents are never included. Built-in tools and dynamic MCP schemas use the same error details, including nested settings validation. Remote HTTP failures retain the status code, distinguish remote request rejection from local argument validation, and never expose response bodies. MCP `isError` results retain their original content and are recorded as `mcp.callFailed`, not successful tool calls. An error does not prove that a remote operation had no effects; unknown outcomes still require inspection before retrying.

File mutation inputs follow OpenCode's compact contract: `edit_file` takes `path`, `oldString`, `newString` and optional `replaceAll`; `write_file` takes `path` and complete `content`; `apply_patch` takes `patchText`. Ordinary file content is always a string, including serialized JSON. Secret-containing text uses separate [protected text fields](protected-tool-text.md), with exactly one ordinary or protected field per input. Edit/write default to `root=computer`; explicit `root=files` and administrator options remain available. Parent directories must exist. Writing creates or overwrites; use exact-text editing for partial changes. Models do not supply revision hashes. Changes apply to the current tool-execution state, not a whole-file revision retained from an earlier model read. The Agent retains its mutation lock and publication-time revision checks for edits/patches; external changes can still race, and a multi-file patch can partially apply. `file.patchIncomplete` retains the failed paths and, when recognized, a stable filesystem `error.params.causeCode`. Even with zero completed operations, inspect the affected paths before trying again; the failed operation itself may have changed them. Dirty active files, no-follow boundaries and all permission checks remain binding. Direct user editor/API saves still require their expected revision.

`apply_patch` prefers exact matches. If there are none, it ignores surrounding spaces and tabs for locators and trailing spaces and tabs for hunk context. Matches must still be unique and unchanged lines preserve their original whitespace. `file.patchContextMismatch` identifies the one-based hunk, match target and reason without including source text. The tool description for these rules changes the offered schema prefix once.

`delete_path(elevated=true)` uses the existing administrator authentication and separate `filesystem.delete` authorization for one computer path. Its approval shows whether deletion is recursive; the structured administrator worker calls the normal no-follow filesystem deletion, not a shell command. The Agent must support this administrator operation. Deletion is irreversible and recursive deletion can partially complete before an error or interruption. Ordinary deletion remains the default; known OS permission failures may justify explicit elevation, but do not authorize it.

Native Linux file operations do not traverse symbolic links, including common `/sys/class` paths. Blocked traversal reports `file.symlinkForbidden`, not a missing directory; administrator execution retains the same restriction. Regular virtual files can be read without relying on a nonzero reported size. System diagnostics beyond native file support may use shell execution only under its independent permissions and target checks, never to override denied consent or hard policy boundaries.

Repair presentation is host-only metadata. Argument/batch repairs, safe edit-precondition failures, supported transient retries and required-workflow repairs stay neutral while the run continues. A successful same-tool/same-target call marks its pending repair recovered; earlier attempts in that repair chain are superseded. Unresolved repairs become visible when the run ends. Denials, user questions and uncertain/partial effects remain visible immediately. Canonical calls/results and model projection are unchanged by repair presentation; a successful unrelated tool does not hide a pending failure.

Empty model responses, simulated tool calls, and unresolved privacy placeholders in direct tool arguments can be repaired before the rejected response is recorded. The host clears the streamed draft and appends a temporary instruction to the next request's context without rewriting the system prompt or replaying rejected arguments. A text-only call envelope outside Markdown examples gets one repair attempt per run while tools are available. The host never executes the envelope; only a structured call can enter normal validation and authorization. PDF previews stay attached to the user message that supplied the upload. For privacy placeholders, the host shows a notice and allows one repair request until it accepts a response. The repair uses a fresh request-local restoration map and the normal tool permission checks. If restoration fails again before a response is accepted, the run stops without displaying the rejected calls or their arguments. Debug diagnostics record the call's position within the rejected batch and whether the marker was malformed or unknown to that request, never the marker or argument values.

Model-facing declarations are separate from the effective executable tool set. `tools/discovery.py` defines the stable chat core and workflow exceptions; the registry supplies schemas in declaration order. New optional built-ins default to discovery. Memory and notification schemas remain stable even when their calls require discovery or a specific workflow. The executor checks the current profile, session, model capabilities, integrations, advertised operations and limits. A retained schema or catalog entry cannot make an unavailable tool executable or trigger approval for it. See [tool loading](integrations.md#effective-tool-set).

The OpenAI-compatible adapter records whether tool arguments were missing, empty, invalid JSON, not an object, or parsed as an object. This describes what reached the argument parser, not what the model originally emitted. Repeated failed calls get one correction round per failed signature. Duplicate calls in the same model response do not consume additional chances. Debug diagnostics link a blocked retry to the original call ID and error code without recording its arguments.

Every operation authorizes its actual effects/resources before access or mutation. Host metadata preflight may discover read-only resource identity/ACL information without releasing content to the model. `Context.ask` applies hard boundaries, concrete policy and matching grants before persisting an approval and waiting. The approval transaction records an allowed scope before resuming. After approval, policy, binding, resource and revision state are revalidated. Denial stops the dependent operation; a copy denied at source does not ask for destination access.

Group names, UI labels, external descriptions and model arguments never grant authority. Tool handlers use host context and services rather than coordinator internals or provider SDK objects. [tool-permissions.md](tool-permissions.md) defines the exact defaults, overrides and declaration rules.

### Profiles and workflow

Core profiles have protected IDs and names and cannot be deleted. Administrators edit them through the regular instance profile update using the core ID as `baseProfileId`. Only differences from shipped values persist. Reset sends the original description and empty overrides, preserving enablement, tool access, integrations, model and persona assignments.

Custom profiles inherit one effective core base, not another custom profile. Sparse absence inherits; explicit null/false/empty values replace where valid. Global disablement remains binding. Personal profiles require `personalProfiles` and access to their base. Without `toolRules`, the profile inherits tool permissions instead of applying personal overrides. Integration permissions remain on connections.

Across profiles, the host prompt asks the model to compare each requested outcome with the actual result, finish missing authorized work and disclose blockers or verification gaps. Advice, plans and reviews are deliverables in their own right. This guidance adds no review call or permissions.

Plan asks for recognized file, shell and session-file writes/deletes, but its instructions still forbid implementation. Its analysis temp directory is not permission to change a project. Build implements only an actual user request, not merely a profile switch or approval. It checks the agreed behavior even when tests pass; simplification removes obsolete state and branches rather than relocating them. Sysadmin inspects state and requests authorization for changes. All three automatically allow ordinary computer reads, even for public models. Plan/Build ask for file access outside the workspace; Sysadmin allows that area. Shell is workspace-independent.

Interactive uses Build's tool availability, access defaults and implementation guidance, but its prompt defaults to analysis and discussion. Only an explicit implementation request authorizes task-scoped changes and necessary verification; agreeing with a proposal does not. It completes that task across tool rounds, pauses when the user returns to discussion, and returns to analysis after completion. These are model instructions, including for delegation, not a host state machine or a technical write lock. Existing tool authorization remains independent. Interactive requires the same computer/directory prerequisites as Build and inherits the shared coding response/context guidance and conditional model-family implementation instructions.

Plan, Build and Interactive offer `secret_input`, `variable_read` and `variable_write` by default for [protected credential input](questions.md) and personal variable access. Durable storage requires an explicit user request. Explicit tool restrictions and permission checks still apply; input grants no action rights.

Plan, Build and Interactive share a provider-neutral response contract: answer or outcome first, short answers to questions, normally 3-7 plan steps, and implementation summaries limited to results, relevant checks and blockers. Settled decisions, work narration and code already written to files are not repeated unless requested. Explicit requests for detail and necessary risk, failure or verification information take precedence over length targets; execution and verification remain unchanged. Derived profiles inherit this guidance unless they replace `instructions`.

The global host contract instructs user-facing replies, including template headings and
status labels, to follow an explicit language request for the current task, then the
user's preferred-language setting, then the trust-filtered maintained profile's
`primaryLanguage`, then the current request's language. The preference is loaded once
per run and rendered as data beside maintained user context, not in the stable host
contract. Code, commands, paths, branch names, hashes and verbatim quotations remain
unchanged; repository language rules still govern written code, docs and commit messages.
Internal delegated responses remain English.

`maxSubagents`, `sessionWritePaths`, repository instruction loading and temporary-file access are inherited workflow fields. Plan, Build and Interactive default to 4 subagents; the other shipped profiles default to 0 (disabled). All shipped profiles have no additional managed write-path restriction (`sessionWritePaths=null`). A custom non-null list restricts managed writes to those normalized relative paths; `[]` denies them. Models and reasoning are separately resolved through [defaults/templates](session-templates.md).

The optional checklist is message-backed reported progress, not authority or independent verification. Successful snapshots replace earlier state chronologically. Compaction seeds only the covered checklist checkpoint; later results supersede it, and current checklist output is not silently shortened.

### Repository instructions

Plan/Build/Interactive enable automatic repository instruction discovery. It reads only authorized regular files on the selected owner-bound computer, within the current-directory/verified Git boundary and relevant read/change targets. It never follows symlinks or creates speculative approvals. Navigation, shell or write grants do not authorize instruction reads or rule-directory listings.

| Files | Scope and activation |
| --- | --- |
| `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `.claude/CLAUDE.md` | The containing project directory and its descendants; nested files join when their directory is read or targeted. For `.claude/CLAUDE.md`, the scope is the parent of `.claude`. |
| `.github/copilot-instructions.md`, `.cursorrules` | The verified repository root and its descendants, or the current directory when no Git boundary can be verified. |
| `.github/instructions/**/*.instructions.md` | `applyTo` globs relative to that repository root; only active for matching read/change targets. |
| `.claude/rules/**/*.md` | The directory containing `.claude`; optional `paths` globs restrict activation to matching targets. A pattern without `/` matches basenames recursively; a leading `/` anchors it to that directory. |
| `.cursor/rules/**/*.mdc` | The directory containing `.cursor`; `alwaysApply: true` loads the body unconditionally, otherwise `globs` require matching targets. Description-only rules expose metadata for model-directed reading when relevant; manual rules expose their path and require an explicit user request before reading. |

Rule directories are discovered recursively only at the repository/current-directory boundary and relevant descendant directories, not by scanning the whole repository. Nested organization folders inside a rule directory do not change its base scope. Copilot and Cursor accept comma-separated globs; Claude accepts a YAML list. Supported patterns include `*`, `?`, character classes, recursive `**` segments, bounded `{a,b}` expansions and literal parentheses in directory names such as `app/(auth)/**`. Matching is case-sensitive and uses normalized `/` separators, including on Windows Agents. Empty frontmatter has no metadata: Claude rules remain unconditional and Cursor rules remain manual. Negated patterns, extglobs, malformed metadata, YAML aliases and duplicate keys are rejected with an incomplete-instructions notice, never treated as unconditional rules.

Applicable files combine in deterministic order; more specific directory rules override parent rules. No vendor filename wins conflicts at equal scope: the model must surface unresolved conflicts. Host rules, profile constraints and the latest user request retain precedence. This is format compatibility, not execution of another harness: personal/home-directory settings, tool-specific agent exclusions such as `excludeAgent`, configuration-selected filenames and automatic `@` import expansion are not interpreted. Referenced guidelines remain normal permission-checked file reads.

Discovery is bounded to 64 relevant directories, 64 rule-directory listings of at most 256 entries each, 256 candidate instruction files, 32 KiB per file and 64 KiB of aggregate file reads. Root `.github/copilot-instructions.md` and `.cursorrules` candidates come first so descendant candidates cannot displace them at the file limit. Context fitting may omit additional files or available-rule metadata. Unsupported, denied, malformed or truncated inputs produce the existing incomplete-instructions notice. Enabling these formats or changing their deterministic priority intentionally changes the repository-context prefix; unchanged applicable rules remain stable across subsequent tool rounds and persisted history.

A bounded process-local cache reuses historical target-to-directory discovery, isolated by owner, session, computer and working directory. A separate bounded turn-local cache reuses instruction discovery I/O in the same workspace after fresh read authorization, including before effects. New paths are inspected on demand; recognized writes to rule files and file-tool directory or path moves, copies and removals invalidate the snapshot. Changes made outside those tools or with unrecognized shell targets can remain unseen until the next turn. Before effects, discovery includes the historical directories and uses the model snapshot's aggregate file budget, so unchanged size omissions do not defer tools. Permission decisions are never cached.

Separately authorized complete listings of relevant directories eliminate individual probes for absent candidate names and absent rule-directory ancestors. Denied, failed, malformed or truncated listings fall back to individual checks. Existing candidates retain their own read authorization. Independent directory listings, rule-directory probes/listings and candidate-file stat requests overlap with at most 16 in-flight filesystem requests per discovery. Shared policy inputs are loaded once per discovery, including a separate fresh load for each pre-effect check. Every accessed path still receives its own policy decision; the connection is released before remote filesystem calls. Rule-directory batches are consumed in their original queue order, preserving discovery limits and candidate priority. Authorization failures retain their original error type. File reads and aggregate-budget accounting retain their deterministic directory order. Failed or cancelled discovery drains its pending requests.

Discovery returns authorized entries and an incompleteness flag. `ContextManager` fits whole files to the remaining request budget, never partial instructions. New or changed applicable instructions defer a mutation and the remaining batch until the next model request includes them; unchanged budget omissions do not repeatedly defer.

Summaries preserve decisions and remaining work, not authorization inferred from old plans or retrieved data. Profile reminder placement follows the [prompt construction contract](#prompt-construction-and-cache-stability).

## Prompt construction and cache stability

New foreground `shell_run` results keep up to 30,000 combined stdout/stderr characters inline on success. Larger successful results get a 2,000-character preview. Failures and timeouts keep up to 10,000 characters, with a preview of that size for larger outputs. Excerpts favor the end (roughly 25% head, 75% tail); escaping, privacy and context limits can reduce them. Keep status and a `session_tool_result_read` reference when shortening. Readback cannot recover bytes already dropped by the Agent. Background delivery and `shell_job` have separate limits.

All three serializers check the same assistant and destination binding before using native replay state. Protocol-specific guards still apply, including the prefix check for signed thinking. Responses replay items and Chat Completions `reasoning_details` use deterministic object key order because JSONB can reorder nested keys on load. This encoding change can affect the first follow-up to an older request. Array order, opaque strings and tool schemas are unchanged.

For two differing assistant entries, `firstDifference.changedFields` lists the fields whose values changed. Unknown fields are grouped as `other`. `keyOrderOnly` means that only object key order changed, not the values. The comparison uses process-local keyed digests, not stored message copies. A serialization difference does not establish a provider cache miss, and identical serialization does not guarantee a hit.

Preserve the longest **unchanged, still-authorized** provider prefix, not a permanently frozen prompt. Logical assembly is shared; adapters own protocol-specific message/schema encoding.

`ContextManager` owns chat context placement. Chat rounds and standard chat evaluations use its chronological projection and the prepared-request dispatch contract; experimental evaluation layouts intentionally differ. Features supply named observations or source-bound data, not message positions or message-list callbacks. Each observation declares its source and retention policy in `agent/context.py`. See [AGENTS.md](../AGENTS.md#prompt-construction-and-cache-stability) for the required approval before changing this contract.

Outlook uses the same model and tool loop and `ContextManager` as chat. Each request supplies task instructions as workflow guidance. The switch from the original Outlook-specific prompt starts a new provider prefix.

Execution mode and retention are independent. A run's non-interactive policy (`agent/noninteractive.py`) allows only explicitly offered integration reads with current automatic permission, never requests interactive approval, and does not compact through another model. An `ephemeral` session is hidden from history, search, debug tools and indexing. Outlook combines both and deletes the session after one request. Internal voice keeps an interactive session for the connection.

1. **Keep the checkpoint prefix stable.** Preserve the ordered native schemas, system contract, and initial trust-filtered user-profile snapshot within a checkpoint. Do not put changing time, counters, inventories or executable offers in the prefix. Send declarations in the selected protocol's normal tool field. Discovered tools use `search_tools` and `call_tool`, not provider-specific schema updates. The host executor alone determines availability and authorization; schemas and history grant neither execution nor new reads.
2. **Append changing guidance.** Put Tool Guidance, Computer Guidance and Runtime Guidance at the current user turn or completed tool exchange. Keep the current unavailable-tool list in the short round guidance so a readiness change does not repeat the tool instructions. Replay retained updates at their original positions. New guidance replaces or withdraws only the matching earlier guidance for current use. Runtime Guidance can replace the initial profile facts without rewriting the system prefix; null removes a fact and a direct user correction takes precedence.
3. **Use deliberate boundaries.** Provider, model, route or pseudonymization changes, compaction, a new image batch and upgrades that change serialized contracts can start a new prefix. A cache entry can expire (TTL) even when the prefix is unchanged; do not assume hits or extend retention to compensate. Keep reasoning effort stable unless explicitly changed or adjusted as a last-resort repair. A cache boundary is not a history visibility boundary.

Chat Completions sends the host prompt as a leading `system` message. Responses sends it once as the first `developer` message in `input`, so it is eligible for prefix caching. Subsequent host messages stay at their source position. Moving the prompt out of top-level `instructions` changes existing Responses prefixes once.

Native Anthropic Messages requests use [five-minute prompt caching](https://platform.claude.com/docs/en/build-with-claude/prompt-caching): explicit breakpoints on the last tool, the last leading system block, and the last eligible conversation block. Host updates use a mid-conversation system message where the selected model and placement allow it; otherwise they use labeled user-role text at the same exchange, after any paired tool results. Signed thinking is replayed only for a matching destination and unchanged earlier input, compared after pseudonymization when enabled. Changes to tool definitions or reasoning settings can miss the cache; short prefixes may not meet the model's minimum. Cache reads and writes come from Anthropic's reported usage.

### Model selection and session history

Selecting a chat model, including explicitly switching to a profile with its own model, authorizes that destination to receive **this session's retained history** without a separate data grant. Model separation is a best-effort control on new access, not isolation between models in one conversation. A separate provider configuration, account or endpoint does not isolate that history either.

With model separation enabled, `publicModelSwitch` allows a private-to-public switch (`allow`), warns once in the UI (`warn`, default), or excludes public chat models whenever the session or current model is private (`block`). The backend enforces the block, including profile changes that take effect at send time. An enabled legacy `blockPublicChatInPrivateSessions` maps to `block`.

When a deliberate chat selection changes model class, `sessionTrustOnSwitch` preserves the session classification (`keep`), changes it only to private (`private`, default), or adopts the new class in both directions (`follow`). The classification covers the entire session, not existing memories. Opening a session, resolving the same class, explicit run overrides, original-model retries and helpers do not trigger this rule. `hideSessionTrust` only hides the manual control. Disabling model separation preserves these settings but suspends their effects.

The selected model can also receive this session's maintained context, safe status details for pending requests, and eligible background shell results that finish after a switch. This does not transfer permissions or expose protected input.

Adaptive and internal voice providers supply policy, not credentials. Each virtual model owns its bindings, including the Adaptive classifier. Before routing, Adaptive reports the least private classification across provider and destinations. New agent access uses the provider and selected tier. Pseudonymization is additive per destination, and a memory denial on either Adaptive or the executing chat target applies to the run. Inherited children retain the Adaptive policy without changing direct model settings. Internal voice uses the entire stack for spoken approvals and spelling hints; this does not change the working agent's profile, trust or Memory policy.

An Adaptive selection authorizes its classifier for the current request (up to 8,192 characters) and the most recent five completed request/reply pairs from that session. Group user corrections with their run. In a fork, pair copied messages by retained run markers within the copy, never by adjacency or by reading the original session. Both classifier transports receive the same chronological history. Pack newest first within 4,000 additional characters. If the newest pair alone is too long, retain its ends only when safe to excerpt. No attachment bytes, tool results, reasoning or memory envelopes are added. Any of the three direct chat targets can receive the retained conversation. The session keeps the virtual selection. Run preparation binds the concrete model, trust, pseudonymization and effort before context assembly; tool rounds do not reclassify. Missing destinations or invalid classifier replies stop the run. The optional `adaptive.resolved` diagnostic records the tier and timing without prompt text. A different target on a subsequent turn is a normal model change, not a transfer of tool grants or native replay state.

The `decision` capability uses one SystemOne choice question with four ordered options: expert, fast, thorough and missing context. Adaptive selects expert at a probability of at least 20%, even if another option leads. Otherwise fast requires at least 65%. All other requests use thorough, retaining the missing-context classification when it leads. Only validated probabilities enter diagnostics. Scores do not grant access or change tool policies. The classifier uses its own destination privacy settings and the `adaptive_classifier` usage category.

Freeze the final chat request's replay metadata immediately before the first transport attempt. Budget estimates, draft requests, and credential preparation do not commit it. An interruption or network failure after that boundary does not roll back the committed context; MatoLoop cannot reliably tell whether the provider received it.

Native replay additionally requires an exact match on adapter, provider, configuration ID, API type, resolved API model, service tier, credential ID, endpoint, model trust and protection mode. Protected replay also binds the destination and session protection key identity. Replacing a chat API key creates a new credential identity; a stale configured credential cannot silently become anonymous access. Missing scope fields on old records disable native replay, not the visible conversation. A Codex token refresh for the same account does not change that identity.

Never silently replace an unavailable chat selection or automatically select a public chat default for private history. Require a model choice instead. Selecting the parent model also authorizes it to inherit a subagent’s retained history on the next task when no subagent override remains, even across a private-to-public switch. This does not authorize an arbitrary fallback or extend tool permissions. Configuring a helper authorizes the input needed for its specific purpose, not its use as a replacement chat model. This includes sending private history to a public compaction model.

Keep retained messages, tool exchanges, delivered background shell and child results, Memory envelopes, session snapshots, document excerpts and host updates at their original turns or exchanges across model, provider and trust changes. Compaction checkpoints are history too. Preserve context and media limits, including image eligibility and eviction. This is not permission to send hidden data, unsent notes, credentials, raw provider state or native reasoning. Transport reuse and reasoning replay have separate destination checks.

Apply the current destination's pseudonymization to outgoing text. Never reverse placeholders in an already pseudonymized snapshot to reconstruct earlier values. Secret protection, reference expiry and request-local restoration rules still apply.

Revoking a computer, path permission or skill does not remove delivered copies. Replay them in place without rereading or reauthorizing their sources. Append changes to the active computer, removals of repository rules that no longer apply and inactive skill notices. Historical paths, instructions and availability notices do not establish current access or rules.

New reads and actions still require live offers, ownership, permissions and revocation checks, including access to other sessions, private Memory and profile fields. Delegation limits still apply. A delivered child result is not access to the child transcript.

### Assembly order

`agent/context.py` owns the timeline. Pair calls and results in canonical order before filtering or reordering. Without run provenance only an uninterrupted batch can match. Forks retreat before any call split from its result. `ContextHistory` selects one gap-free checkpoint for Memory, discovery, skills and compaction. A parallel or pending exchange inside its coverage invalidates it for the whole turn. A database loading optimization may defer bodies but cannot select coverage. `ContextManager` decides when to repeat Memory, computer and profile guidance and when to replay a delivered skill result. `agent/projection.py` renders individual records without a separate chat assembly loop.

`turn_context.py` prices candidates. Rebuilding offers after compaction or discovery expiry shares the same three-probe budget. `ContextManager.seal_chat` binds messages, media, price and checkpoint identity (including its content digest) to the intended usage. `ProviderService.complete_chat` consumes the sealed request once. The dispatch callback commits its receipts before transport. Retries share that commitment. Diagnostics use counts, timings and fingerprints, not a second copy of the input or tool definitions. `ProviderService.complete` is reserved for helpers and standalone evaluations, never chat.

Register context policies in `_CONTEXT_SOURCES`. While fitting, an unresolved observation does not withdraw earlier guidance. Once fitting ends, an absent observation withdraws it just like an empty value. Dropping a tool from a size-limited catalog does not revoke it: retain its advertised signature until it changes or becomes unavailable. Identify inactive skill results by occurrence, not by a possibly reused call ID alone.

Bind turn snapshots, preview limits, readback cuts and delta receipts to their priced source messages. Strip host-only metadata before transmission. Replay delivered snapshots at those same rows; do not infer them from current observations. Temporary references require a live match and never become replayable text. Compaction checks original tool provenance, including nested history pages, before clipping. Only the [same-destination handoff](#generate-a-handoff) may reuse verified live references. A user anchor already covered by a checkpoint is for chat orientation only, not new summary evidence.

| Part | What belongs here | When it may change |
| --- | --- | --- |
| **System context and tool schemas** | Stable host and security rules, the profile authority contract, the initial trust-filtered user-profile snapshot, and ordered tool declarations. | Keep the transmitted profile snapshot stable within its checkpoint. Save only the transmitted form, not a second copy of the raw profile or restoration authority. Later profile facts go in Runtime Guidance. |
| **Retained-context boundary** | The compaction summary, covered checklist and eligible skill checkpoints before retained history. | Coverage advances with compaction. Select skill checkpoint text with current access on first use, then keep it stable. Mark inactive skills in new guidance. Do not recheck the sources of a stored summary. |
| **Chronological turns** | Messages, paired tool calls and results, and eligible reasoning and media at their source exchange. Skill instructions accompany the original load result; reference reads remain at their source. Memory envelopes prefix their originating user message; timestamps and profile/workspace reminders stay with their turn. | Append new turns; do not rebuild retained turns from current state. Only the latest profile reminder defines the current workflow. Preserve the first-turn Memory initialization marker where needed for the provider checkpoint. |
| **Chronological host updates** | Tool and Computer Guidance, catalogs, availability, repository rules, automation overview, tool budgets, research, workflows, pending reviews and repair hints. Runtime Guidance covers identity, persona, language, project context and updated profile facts. | Keep sent updates at the original user turn or completed exchange. Append changes and withdrawals. Only the latest applicable state governs; a historical review is not consent. New reads require current authorization. |
| **Optional upload excerpts** | Document text and PDF visual observations use remaining input headroom. | Replay the sent text at the original upload. Source changes and deletion affect new reads, not this retained history. |
| **Live references** | Temporary environment references from the current run or session. | Keep only an anchor, binding and digest in context updates. Render the current text at that position only while unchanged and valid for this destination. Replacement, withdrawal or expiry can invalidate that prefix. A handoff additionally requires a successful delivery receipt. |
| **Model configuration** | Positional changes on routes that support them. | Freeze the transition after the last sent item, even if a draft is later discarded. Internal markers never become assistant turns, media targets or user-visible content. |

`/fork` remaps deferred exchanges and anchors for retained upload excerpts and skill results, without rewriting the text. A copied readback page links its captured ID to the earlier copied result, retaining the sent page limit even across successive forks. This link is not valid for new reads. Do not copy live reference authority, active model configuration, native continuation bindings or checkpoints that could contain excluded job output. Reload and fork accept only gap-free cuts between complete exchanges. A parallel user turn is still a user boundary for browser evidence, regardless of which run resumes.

`test_context_architecture.py` guards the chat entry points and module boundaries. `test_context_manager_contract.py` verifies candidate binding and compares serialized requests across protocol, privacy, ownership and reload changes. Check the first differing section or item without dumping the prompt. For Anthropic, compare blocks in order and ignore the moving conversation cache control. A deliberate boundary (destination, expiry, compaction, media, redaction or contract change) needs its own asserted behavior, not a blanket exception to the prefix check.

Interactive and automated turns in one main chat keep the same native declarations. Availability guidance and the executor still exclude `shell_job` and `end_turn` from automations. Use deterministic JSON for structured host messages. Rebuild dispatched calls from projected arguments, including the original position of an unambiguous `_reason`; do not store unsanitized arguments for replay.

Filter `secret_input` results against the current run and session on every projection, including historical turns and nested readback. A new user turn alone does not expire a session reference. Skipped inputs remain unanswered. Browser snapshot deltas and repeated tab inventories use only visible observations within the turn; host guidance is not a new user turn. Navigation, missing or shortened snapshots and errors still invalidate the affected baseline.

An interrupted or superseded draft retains the reasoning configuration of the sent request, not a completed native response. A host-only stop before dispatch or between rounds is marked separately and does not reset reasoning settings. A model response with missing provenance or a different destination still breaks the configuration lineage. For overlapping runs, see [run continuations](run-continuations.md).

All providers use this placement. `ContextObservations` takes source text and one destination for the whole projection. Live turns and prompt fixtures share the same ordering, binding and withdrawal rules. A [CalDAV default](integrations.md#caldav) is a tool argument fallback, not a trailing reminder. The changed schema and guidance can invalidate an older prefix once. The adapter rebuilds the wire representation for the selected route. Text-only routes keep image notices at the source message even if a newer revision replaces the visual reference. PDF visual observations replay as upload excerpts.

Eligible streamed Codex and GitHub Copilot chat rounds use WebSockets by default. The provider-level setting takes effect on the next model round; turning it off selects HTTP streaming without restarting the backend. The instance switches `MATO_LOOP_CODEX_WEBSOCKET_ENABLED=false` and `MATO_LOOP_COPILOT_WEBSOCKET_ENABLED=false` override the corresponding provider settings. As in Codex `rust-v0.174.0`, a delta requires matching request properties that affect continuation and the complete previous input plus finished output items. Per-frame routing metadata and stream delivery options do not invalidate continuation. An exact match can send an empty delta. MatoLoop also requires the same authorized binding and a replayable output projection. It normalizes JSON tool arguments and ignores output-only text annotations and log probabilities; text, phases and opaque reasoning still have to match. Without a matching checkpoint, send the full current projection, reusing the authorized socket if available. Socket reuse and provider-reported cache reads are independent.

The shared Responses socket pool reads while idle to retire closed, failed, or unexpectedly active connections before reuse. A socket older than 55 minutes is replaced before the next request, which sends full input without a prior response ID. If completion re-encrypts a reasoning item, the checkpoint and replay use the matching completed stream item’s encrypted content only when the projected output otherwise agrees.

For session-bound pseudonymized replay, the checkpoint expects an empty public summary on encrypted reasoning items, just like the full request. This applies only to the finished output after checking the stream against the terminal response. The actual input history, reasoning IDs, encrypted content and authorized destination must still match.

Codex and GitHub Copilot share the Responses WebSocket retry policy. Disconnects, timeouts, overload and rate limits use delays of 2, 5 and 10 seconds unless the provider supplies a valid `Retry-After` delay, capped at 30 seconds. An unavailable upgrade or explicit continuation rejection can switch to HTTP with the full input, consuming one of the same four attempts. An ambiguous disconnect after sending retries on WebSocket, not HTTP. A Codex delta rejected before generation with an uncoded `invalid_request_error` can also fall back if no unrelated parameter or classified error is reported.

The Responses WebSocket timeout bounds setup and sending, then each wait for the next frame, not the total generation time. Across chat providers, automatic transport retries stop once non-whitespace answer text has been shown. On provider failure, the visible text is saved as an interrupted assistant message before the separate runtime error. Reasoning alone or text held back by the agent does not prevent an otherwise eligible WebSocket or Codex retry.

A retry discards the unfinished attempt and asks the same model again with the same prepared input; only a completed model round can dispatch tools. Stop cancels the wait. Invalid data and context-limit errors do not trigger transport retries. An unclassified structured provider error after the response starts permits one retry on a fresh WebSocket only on the first attempt, before visible answer text, and without a tool signal or definitive rejection. A provider may have processed an interrupted request even if it reports no usage.

GitHub Copilot uses the shared WebSocket when the model catalog advertises `ws:/responses` for the Responses route. Resynchronize existing models to pick up that capability. Copilot sends the initiator in each WebSocket frame instead of the HTTP `X-Initiator` header. The resolved Copilot API origin is cached briefly per credential fingerprint and invalidated on explicit HTTP authentication or route rejection.

With debug recording active, use Debug MCP `get_run_timeline` for the affected run. Within the same `model:N` round, `model.transportCompleted` identifies a successful first transport attempt, `model.transportFailed` identifies a failed attempt (including the last), `model.retry` gives the next transport attempt and delay, and `model.transportRecovered` identifies a successful retry. This applies to chat providers regardless of adapter. Transport details such as stage, socket reuse, full or delta input, and HTTP or close status are shown when available. The failed attempt records whether a response start was observed and whether MatoLoop retried, switched transports, or stopped, with the reason and fallback transport if applicable. The failed attempt can include the recognized provider event kind and parsed retry delay. Provider codes and types are filtered as bounded identifiers without a fixed list of values; parameter names remain allowlisted. Other supplied values are labeled `unrecognized`. Provider messages, raw headers, and response IDs are not recorded in these events. A socket close code alone cannot identify which network component caused the interruption.

All transports use the same tool argument parser and batch validation. Call IDs must be unique within a response. Missing, empty, malformed or non-object arguments cannot execute, even for tools that accept `{}`. Keep the error category for repair, not the malformed text. A Chat Completions stream with calls needs a finish reason or `[DONE]`; order calls by index, not arrival time.

Tool history, approval payloads and confirmed edits use the same safe argument representation. Derive display information from that representation, never the reverse. Keep the spelling of validated URL origins when only case, default ports or an implicit root slash differ. This does not change validation or network execution. Confirmed edits replace the canonical call arguments. The tool result marks edits; historical overrides remain authoritative until replaced. Never recover redacted fields from provider output to make a continuation match.

Responses uses one finalizer for HTTP, streaming HTTP and WebSockets. Completed output or indexed finished items can supply text and calls without deltas. A subset of finished items must match the corresponding slots of the complete terminal output. When streamed text is an exact prefix of a completed answer, emit only the missing suffix. Unfinished or conflicting calls cannot be dispatched. Parse tagged reasoning across text blocks. Retain the order of reasoning, assistant messages, output text blocks and function calls under the same replay binding. Nonstandard layouts carry a digest of the layout, wire text and ordered call IDs, not a second copy of text or arguments. Hiding a workflow draft never restores suppressed text or discards the layout of a textless exchange. Rebuild from the current projection only. If the boundaries no longer match, use normal reconstruction. The socket still compares the complete output before sending a delta.

`continuationBlockedBy` explains full input and `checkpointBlockedBy` explains a rejected output checkpoint. Bounded process-local diagnostics distinguish `idleClosed`, `idleError`, `idleUnexpectedFrame`, `idleTimeout`, `poolEvicted`, `connectionInUse`, `streamCancelled`, `connectionDiscarded` and `retryWithoutConnection`. `previousCloseCode` belongs to the retired socket. `noMatchingConnection` means there is no more specific evidence. Tool-result attribution uses the call ID and its occurrence in the ordered request; IDs may repeat across exchanges.

Read `model.completed.cache` along three independent axes:

- **Input**: `comparison` compares the serialized full input to the preceding completed chat input for this owner and session. A changed destination or privacy binding starts a new baseline (`destination-changed`). `mediaEvictedCount` reports the sealed selection's exclusions. `media-eviction` requires a first difference at a previous media item as well. `turn-not-retained` means the previous user turn is absent from the current view, not necessarily an undo.
- **Transport**: `transport` summarizes only the successful attempt. `append` can coexist with `outputChanged`: the old input matched, but the replay of the last output did not. `outputDifference.position` counts all output items; `functionCallIndex` counts only function calls, both one-based. `changedFields` reports categories, not values. For assistant messages check `phase` and `content` (including empty blocks). `replayEncodingChanged` marks a delta where the last output matched only after normalization. Earlier inputs must still match, including argument strings.
- **Provider**: `cacheReadStatus` distinguishes positive, zero and missing counts. `inputTokenDelta` is current minus previous reported input. For a nonshrinking append, `uncachedBeyondGrowthTokens` is previous input minus current cache reads, floored at zero. This is not guaranteed savings or proof of a provider miss caused by transport. Responses adapters report optional `providerComparison`, `providerMissReason` and `reasoningRemoved` counts by reason only when supplied. Missing evidence is unknown. No diagnostic request or response ID is added to the conversation.

When only arguments differ, `outputDifference.toolName` and `argumentChanges` identify up to eight declared top-level fields (`added`, `removed`, `changed`). Other changes are counted in `omittedArgumentCount`; no values, nested keys or fingerprints are reported. This detail requires an offered schema and two parsed objects with at most 64 keys each. `providerPreparationChanged` lists which reported fields also changed between projected history and provider preparation (including pseudonymization). An empty list means no change at that boundary; absence means unknown. This is not proof of a specific cause.

For a changed function call, look up the preceding exchange's `tool.completed` by run, `modelRequest` and `functionCallIndex`, not completion order. `argumentDisposition` distinguishes `rejected`, `user-edited`, `sanitized` and `unchanged` at persistence, before later privacy projection or encoding. Field comparisons require debug recording or cache evaluation on both requests. Only chat requests contribute fingerprints. A new checkpoint is reported as `compaction` even when the run that committed it was cancelled before it reported usage.

The same timeline reports `run.started.queueMs` from run creation to admission; `model.timing` reports context preparation, provider duration, the first observed text, reasoning or tool-call signal, and time from the previous tool result's persistence to the next model phase. `tool.completed` reports dispatch and persistence separately. `tool.approvalWait` is a correlated wait within tool processing; timings for parallel calls can overlap and should not be added as wall time. These server-side measurements contain no prompt or result text and do not measure browser rendering.

Project defaults in the model context do not select the active workspace or grant access.

An admission rejection, such as a selected computer being offline, does not establish a model-turn anchor. A later request reuses the last prepared turn's anchor only if freshly computed content still matches. For large, recent requests with comparable options and tools, a provider reporting less than half the estimated reusable input produces a server-log warning. With debug recording enabled, inspect `model.completed.cache` in Debug MCP. The bounded, process-local comparison fingerprints the serialized request. It reports the preceding run and model round when known, the first differing section or history position, and available tool result IDs, names, character counts and projection details. For identifiable host updates, `firstDifference.previous.contextSource` or `firstDifference.current.contextSource` names the observation, not its text. Reasoning configuration changes appear as `configuration_update`. A low-cache warning with `prefixChanged: false` means the compared prefix was preserved, not that the provider's reason is known. Missing cache counters alone do not trigger a warning.

Keep the historical computer selection (ID, original label and working directory) at its originating user turn. Append changes to the live selection, name, connection and system details in Computer Guidance. A historical selection cannot select a workspace, restore a revoked computer or authorize any action. Live bindings require current ownership and an unrevoked computer.

After a reconnect, the next tool selection in the same run uses the selected computer's current operations. This changes runtime availability, not the native schemas or retained prompt prefix. Reconnecting neither grants permission nor replays a command.

When computer switching is available, Tool Guidance tells the model to list computers before selecting a connected match if the task needs a computer and none is selected, or if it clearly needs a different computer. Discovery does not change the system prompt, schemas or permissions.

A vision-capable model receives images at the retained upload or tool exchange. Screenshots, images from `read` and rendered pages are internal attachments, not downloadable results. Reuse an identical published revision in the same session; do not reread a computer path during replay. Uploaded PDF previews belong to the source revision and are removed with it. If storage fails, use available text and report that the preview is missing. Request visual pages again with `read` and `pdf_pages` under current permissions. A filename, path or ID alone never restores an evicted image.

Keep search and verification guidance short in the system prompt. Append citation guidance after a tool returns eligible research sources. Tool-specific usage belongs in the corresponding tool contract.

Apply the same placement to new validated audio, video and document attachments. Only send a native part when both the chat model and the transport support it. Never enroll old non-image attachments retroactively or automatically include voice recordings. Keep binary data out of prompt text, tool JSON and replay metadata. Attachments are not pseudonymized. For unsupported or oversized inputs, `read` uses the existing analysis, transcription or document extraction paths. Explicit line and page selections never expand into a whole native document.

The `media` object in a `read` result describes the original read, not current attachment availability. `delivery: native` means the tool supplied the medium directly for chat; rely on it only when present in the current request. `fallback` identifies the method and its limitations: a description, analysis, speech transcript, sampled frames, rendered PDF pages or extracted text. A separate analysis call is a fallback even when its `mode` is `native_audio` or `native_video` and it uses the same model. Video `media.audio` distinguishes direct audio, analysis, transcription and an absent track. An image with neither native support nor a description is `unavailable`, not visual evidence.

Each chat session, including a child, uses one media window across turns. Use the smaller of the configured context window and the discovered prompt cap, not the remaining token budget: up to 32,000 tokens allow 8 items, up to 128,000 allow 16, up to 256,000 allow 32, and larger windows allow 64. Non-chat helpers keep their existing limits.

At most four items may be non-images. Source data is limited to 50 MiB overall. Images and documents share 40 MiB and 100 pages or images, with at most 20 MiB per source. A single native audio part is bounded by the 120-second segment and 25 MiB limits. Source limits precede normalization and base64 encoding. For media requests to the public Anthropic and OpenAI APIs, the HTTP client also checks the serialized JSON against 128 MB and 512 MB respectively. These limits do not describe Codex, proxies or custom endpoints.

A new user message alone does not remove media. When a batch would overflow the window, retire the oldest half of prior active items, rounded up, then more oldest items as necessary. With a 16-item window and one small image per turn, the seventeenth leaves images nine through seventeen. Eviction changes the prefix but does not delete files or require a summary. Compaction can remove the source exchange. Missing, stale or protected media never authorize substitute bytes.

Delegation (`task`, `task_stop`) and checklists (`todo_write`) are direct tools. In main chats using direct tools and discovery, their static schemas remain visible across profile switches. The current context names unavailable tools and the backend checks the executable offer before dispatch. Main chats discover Memory management, advance permission preparation, session handoff and project creation via `search_tools`; routine file tools and context search remain direct. An active Memory repair keeps its required tools available. Skill catalog entries carry bounded purpose text, not full instructions.

Handoff and project creation use fixed search guidance so switching between Build and Plan does not rewrite the discovery schema solely for these two tools. The searchable catalog and dispatch permissions still follow the active profile.

New turns emit the profile reminder on the first retained use and when its effective instructions change, including a switch back. It includes the turn's tool limit and temporary-write policy. The harness appends tool guidance and availability changes instead of rewriting that reminder or the system prompt. Older stored turns keep their original reminders. Compaction re-establishes the active reminder from the first retained turn's snapshot. Tool execution, authorization and history fitting still use current policy and context limits.

The implementation owners are `agent/prompts.py` (system parts/reminders), `agent/projection.py` and `agent/context.py` (turns, checkpoints, fitting), `agent/turn_context.py` (optional context/preparation), and `providers/base.py` (image selection).

The task contract gives explicit user decisions precedence over recommendations and default precautions, not required approvals or hard limits. The shell guidance allows storing credentials only at the requested destination on explicit request, without exposing their values.

Checklists are optional unless requested. When useful, batch status updates with independent calls. Prefer contiguous reads and group related edits across files. Changing tool descriptions invalidates the affected cache prefix without changing permissions or limits.

Plan, Build and Interactive require a source check before answering questions about a specific implementation or work artifact. This guidance lives in the profile reminder for the current turn; stored reminders and tool availability are unchanged.

The selected computer and `currentDirectory` define the work location. [Git shortcuts](commands.md#ownership-and-configuration) resolve the checkout through Git; ordinary chat does not collect the worktree inventory.

Computer and directory changes append live updates rather than rewriting retained turns. Applicable repository instructions and source authorization still take precedence. [Serialized request tests](../apps/backend/tests/test_context_manager_contract.py) cover Chat Completions and Responses.

The question schema shares one branch for single and multiple choice while retaining a separate free-text branch. Its order remains stable across requests.

Native subagent instructions and the optional `task.input_files` schema field change the system/tool prefix once for affected runs. Child questions enter parent history as host-delivered task updates, not as rewritten tool results.

Inactive capability hints summarize settings/profile locations or workflow prerequisites by category, without listing tool names. Selected-computer context includes platform and workspace paths; use `get_system_info` for hardware details. Shorter host text and field descriptions change the affected provider prefix once; tool order and history serialization stay unchanged.
Browser guidance tells the model to reuse offered or discovered tools and search only when a needed tool or its schema is missing. This wording changes the system prefix once; discovery via `call_tool` still leaves the system prompt and tool schemas unchanged. Tool availability and permissions determine whether the integration can run.

Use fenced Mermaid for static flow diagrams and discover `render_html` for interactive chat content. `render_html` uses the [dedicated preview permission](tool-permissions.md#defaults-and-overrides), stores self-contained HTML in the current session, and publishes the resulting revision. `provide_file` provides ordinary file references. Discovery leaves the native schema list unchanged in chat; the updated `search_tools` description changes the affected schema prefix once.

The shared prompt explains optional `_reason` fields once; tools retain any action-specific guidance and the same argument limits. File-reference instructions live on `provide_file`. These text changes affect the provider prefix once, not tool eligibility, approval behavior, or history serialization.

The automation create and edit schemas put start timing in `schedules` and per-run instructions in `task`. Time windows used by the work itself stay in `task`. The field descriptions change the affected provider prefix once; existing automations and scheduler behavior are unchanged.

`search_tools` finds integration tools and selected specialized built-ins without a connection inventory in the startup prompt. Discovery resolves current eligible bindings and appends catalog changes without rewriting schemas or historical exchanges. See [tool loading](integrations.md#tool-loading).

Known dispatch tools get a bounded catalog of names and short call signatures in chronological host context, not in the system prompt or provider tool schemas. Changes append added or changed signatures and mark tools unavailable only when their dispatch target is gone. Compaction may remove signatures without withdrawing the tool. The catalog is a hint, not an execution offer or authorization.

Computer-MCP routing guidance is a stable host instruction: prefer offered tools or find them in `search_tools`, and report a blocker instead of recreating that access outside the integration. The catalog marks eligible stdio connections as `computer-stdio` before and after discovery. The guidance and stdio tool descriptions intentionally change the old prefixes; the `customize_matoloop` description also identifies explicit stdio setup. Tool argument schemas and retained history are unchanged.

Paperless document-link guidance intentionally changes the account/search/read tool-description prefix. Configured web roots and generated document links are returned as tool data; historical results are not enriched from current configuration.

Microsoft 365 calendar-write and To Do tools, including the task-list completion filter, and signature-aware composition guidance intentionally change the offered integration schemas and inactive-tool inventory prefix. Subsequent rounds retain their stable order. Configured signatures are returned by account discovery as turn-local tool data, not embedded into changing tool schemas or reconstructed historical turns.

Microsoft 365 collections return basic fields, bounded mail/calendar previews and task notes/recurrence-presence indicators; [detail reads](integrations.md#microsoft-365) are needed only for missing information. This guidance intentionally changes the offered tool-description prefix. Richer results append to their originating exchanges; historical results are not enriched from current remote state. The existing session-result reference projection replaces encrypted resource tokens with short deterministic references in both live and persisted history. This intentionally changes earlier projected Microsoft 365 result prefixes; canonical stored results remain unchanged. Resolving a reference still requires its original successful tool result in the current session, then current connection, permission and version checks. It does not confer authority or cache authorization.

Selecting Web IQ intentionally changes the `web_search` query bound and the
`webfetch` passage-query schema and description. Stable Web IQ selections retain
the same ordered schemas across rounds; unrelated providers keep their existing
contracts. Search and Browse results remain turn-local tool data, never rebuilt
into historical turns from current index or crawl state.

### Stability and isolation rules

Image-tool prompt profiles follow the resolved image target, not the active chat model.
For the OpenAI-compatible model ID `Qwen-Image-2.1-Turbo`, generation and editing
receive separate Tool Guidance. Arbitrary model aliases are not inferred. Target changes
do not rewrite the system prefix or change sampling defaults.

- **Do not rewrite earlier turns from current state.** Profile instructions use persisted `agentProfileInstructions`; workspace-change reminders use the originating turn's `turnWorkspace` snapshot. [Retry](run-continuations.md#active-run-continuations-and-elevated-environments) preserves an existing snapshot even on the retried turn and appends current Computer Guidance separately. [Memory replay](memory.md#automatic-context) uses saved envelopes without rereading their sources. Reasoning replay requires its exact provider/model/credential/endpoint/trust/privacy scope.
- **Use the same tool argument history during and after a run.** Ordinary file text stays in the session transcript, follows normal context fitting and compaction, and is readable in authorized tool details and diagnostics. Use protected inputs for secrets; those values and references stay redacted. A `null` protected field leaves plain text intact. File tools reject plain text containing NUL and omit the invalid field from history; the literal sequence `\0` is valid. Live arguments are for execution and approvals, not a history overlay.
  Durable session context uses bounded `session_profile.context_state` data and host-authored `sessionContext` snapshots on originating user messages. Reuse an existing snapshot at its original turn, without checking its sources again. Source edits, revocation or replacement and a switch to on-demand or disabled assistant-session context affect new reads only. New automatic reads check ownership, source visibility and session permissions without creating approvals. Only reads from another session apply the source's trust classification. Notes and processing receipts remain untrusted data, not instructions, authorization or proof of effects.
  Moving Memory envelopes from synthetic assistant answers into their user messages intentionally invalidates older prefixes from the changed contract onward. It preserves turn snapshots, consecutive-envelope deduplication and subsequent serialized-prefix reuse without migrating stored messages.
- **Freeze retrieved session summaries with their turn.** Dreaming may update the source summary, but that does not replace a saved Memory envelope on any later request, including tool rounds of the same turn. History invalidation changes the source revision; summary regeneration alone does not. Summary reading hints stay in the turn-local envelope, and disabled-summary requests keep the existing prompt contract unchanged. [Session-summary tests](../apps/backend/tests/test_session_summaries.py) compare Chat Completions and Responses prefixes across tool rounds and database-loaded follow-ups.
- **Compare serialized input, not just object equality.** Chat Completions and Responses encode tool arguments with sorted JSON keys, including nested objects, so JSONB roundtrips do not change equivalent argument strings. Preserve semantic array/tool order and omit host-only projection fields from provider payloads.
  Previously redacted edits and patches remain paired with their results without reusable text arguments. To retry them, reread the file and supply fresh text.
- **Bound new tool evidence, not its age.** Large text results receive a deterministic per-result preview (16,000 characters plus retrieval framing) with an exact `session_tool_result_read` reference. Canonical content stays unchanged. Known result shapes retain structured outcomes; other results use explicitly partial preview text with bounded metadata. Browser scripts retain short printed output and bounded text excerpts of returned values; tiny budgets may retain only effect metadata. Further shortening of generic previews keeps the exact read-back reference instead of cutting JSON. Tool definitions and integration contributions declare the host-only `output_preview` policy, enabled by default. Checklist state, secret references, already-bounded result-reader pages and Webfetch's dedicated excerpt explicitly disable the generic preview in their definitions. The policy is not a model argument or profile setting and never bypasses visibility checks or context-pressure fitting. Historical results use current installed shared/Agent declarations, independent of enabled instances or current tool availability. Execution records opt-outs in private message metadata for dynamically contributed tools without a static declaration, including after their integration is removed; current static declarations take precedence. Unknown historical names without a recorded opt-out use previews. Remote MCP schemas and response data cannot set the policy. Render previews consistently from retained results across tool rounds and persisted follow-ups; context-pressure omission remains separate. This intentionally changes older oversized result prefixes; the patch context-hunk clarification also changes its offered schema description. Tool ordering, routing and preparation reuse remain unchanged.
- **Keep declarations separate from the executable offer.** Discoveries belong to the session, not the selected profile; current profile availability, resource checks and delegation limits still restrict dispatch. The fixed schema list for main chats includes `shell_job` and `read_skill_file` regardless of job state or skill availability. Budget exhaustion retains the schema array with `tool_choice=auto`; the executor independently stops tool execution.
  Main chats load `notify` and `silence` on explicit request for the current run only. Automation-origin runs offer the authorized tools from the start, subject to the usual workflow and budget limits. Notice corrections update the stored notice, not historical tool exchanges.
  Adding explicit administrator options to `delete_path` and its shared file guidance intentionally changes the stable prefix for requests offering these contracts; subsequent rounds retain the same schemas and guidance.
  Profile-based offers retain `variable_read` and `variable_write` independently of whether `customize_matoloop` has been discovered. Subsequent rounds preserve eligible core tool order and unchanged schemas.
  The updated `customize_matoloop` description changes the prefix once where its schema is included; the fixed main-chat schema list is unchanged by the settings-tool consolidation.
  The `search_tools` description and the assistant identity block clarify how to request a saved name or persona change. The new wording intentionally changes the prefix once, without changing tool availability or prompt placement.
  The optional `variable_read.prefix` and `query` filters for [skill credential selection](skills.md#select-saved-credentials) change that tool's schema when introduced. They do not change tool order, context placement, or retained calls. Query filters before checking access to matching entries.
  The type-specific `question` schema intentionally changes its offered-tool prefix: selection options are structurally required and free-text-only fields are not offered for selection questions. Unchanged offers retain the same schema across rounds; stored-question parsing remains compatible.
  Advertising web search and known-URL fetch preflight intentionally changes the `request_session_permissions` description in the offered-tool prefix, without changing tool order or rewriting retained history.
- **Append delegated updates.** Parent-agent instructions and deferred child results retain their originating messages on replay. Changing the stable delegation contract/schema intentionally invalidates older prefixes; follow-up instructions and results do not rewrite retained exchanges.
  Changes to the direct-work, cost threshold and child reuse guidance intentionally invalidate the stable host prefix once for requests offering `task`; subsequent rounds retain the same guidance.
  The flat `task` schema and separate `task_stop` intentionally invalidate older text and voice tool prefixes once. Retained calls and receipts replay in their original form, including historical batches. Corrections append messages to the same active child run.
- **Reuse preparation, not authority.** The latest identical prepared request may serve estimation and completion within its model turn; changed inputs/bindings require preparation again. The process-local privacy cache has a 64 MiB accounted-byte limit and owner/session-specific marker keys. It can reuse exact-text scans across runs, but every request has its own restoration map. Cache entries, including originals, stay only in memory until eviction/restart, never logs or persistence; rotation of the credential key changes marker identities. Authorization and source visibility remain live.
  With the same session key and input, markers are identical across runs; enabling or disabling pseudonymization changes the prefix.
  [Skill reuse](skills.md#runtime-and-connected-computers) keeps delivered instructions, reference results and readback pages at their original exchanges. Identify inactive results by tool call in an appended notice. Only currently eligible instructions can enter a skill checkpoint.
- **Keep routing adapter-local.** The session UUID supplies `prompt_cache_key` where supported. Codex also sends that same value as `session-id`; other adapters do not receive this Codex-specific header. Reuse the first valid `x-codex-turn-state` within that user turn: as WebSocket `client_metadata`, or as an HTTP header, including fallback. New user messages, run restarts and changed provider/session/model/tier/auth/trust/privacy bindings discard the token. A new turn can still reuse an authorized socket and its continuation checkpoint. The token is process-local and never persisted or logged. Routing hints do not guarantee cache retention or isolation by the provider.
  GitHub Copilot model requests send `X-Interaction-Type` for chat, subagents, compaction, or background helpers, `Openai-Intent: conversation-edits`, `X-GitHub-Api-Version: 2026-08-01`, and `User-Agent: MatoLoop/<Version>`. In top-level chats, `X-Initiator` is `user` only when the last message after ignoring host runtime context is a user message. Subagents, compaction, and background helpers always send `agent`. Account and model discovery requests do not receive these headers. Model requests with a session key send it as `X-Interaction-Id` and as `prompt_cache_key` in both Responses and Chat Completions bodies. GitHub does not document Copilot's cache behavior.
  Codex WebSocket quota events do not count as generation starting and do not block fallback after an explicit continuation rejection. Provider SSE decoding parses JSON once per complete event and allocates a bounded assembly buffer only for events with multiple `data:` lines. Request serialization and cache routing do not depend on SSE framing.
  If a Responses route rejects replayed encrypted reasoning before generation starts, the host retries without those items. A successful response records the rejection for the same binding in assistant metadata. Retained history carries that decision across process restarts without changing the shared context layout. Dropping rejected items can invalidate the existing provider prefix.
- **Keep reasoning effort stable.** Empty-response repair retries at the same effort first; disabling reasoning is a last resort when the model supports it. When effort does change, Codex models explicitly advertising `supports_reasoning_effort_updates` keep the initial request-level effort and append positional `configuration_update` items for reasoning only. Host-authored base/effective effort snapshots are persisted with model responses and reconstructed after JSONB roundtrips. Host deliveries such as child questions and results do not reset this sequence, even when stored with the assistant role. Snapshots contain no opaque reasoning, also work with privacy enabled, and require the same provider/model/credential/endpoint/trust/privacy scope plus resolved API model and service tier. A changed binding or compacted-away lineage starts a new baseline; older turns are not rewritten. Unsupported models keep effort at request level. Refresh model discovery to obtain this capability; it is not inferred from model names.

`model.timing.contextPreparation` separates settings/history, Memory, tool selection, PDF preparation and context projection. Do not sum nested timings:

- `settingsAndHistoryMs` includes session and policy setup (`settingsMs`), loading messages (`historyLoadMs`) and selecting the run's view (`historyProcessingMs`). Compare `historyRecordCount` (canonical rows) with `activeRecordCount` (records after the applicable checkpoint, before fitting).
- `memoryEpisodeSearchMs` includes full-text search (`memoryEpisodeLexicalMs`), successful vector search (`memoryEpisodeVectorMs`) and optional exact-name lookup (`memoryEpisodeNameMs`). These are elapsed times including result loading, not just SQL execution. The shared query embedding (`memoryEmbeddingMs`) is measured separately.
- `projectionMs` includes copying the projection and pairing tool results (`projectionSnapshotMs`), repository checks and request preparation. Preparation counts distinguish full transformations from exact-input reuse.
- `repositoryInstructionsMs` includes authorization (`repositoryAuthorizationMs`), time with at least one remote filesystem request in flight (`repositoryIoMs`, excluding cache hits), and rendering and budget checks (`repositoryFitMs`).

Compare `historyLoadThreadCpuMs` and `projectionThreadCpuMs` with their respective elapsed times. Both measure the event-loop thread, including unrelated tasks but excluding worker threads. Neither identifies the blocking task. File/source revalidation and budget checks remain live. Output-token replay, Responses Lite, extended cache TTL, prewarming and WebSocket transport are not enabled by these mechanisms.

Regression tests in normal backend CI protect [serialized prefixes across tool rounds and live-to-persisted follow-ups](../apps/backend/tests/test_context_manager_contract.py), [argument serialization](../apps/backend/tests/test_provider_conversion.py), [reasoning scope](../apps/backend/tests/test_provider_reasoning.py), [preparation and adapter-local routing](../apps/backend/tests/test_provider_service.py), [privacy scan reuse and isolation](../apps/backend/tests/test_pseudonymization.py), [cross-run session keys and budget finalization](../apps/backend/tests/test_runtime_budget.py), and [repository-discovery request counts and live permission checks](../apps/backend/tests/test_execution_tools.py).

Run affected tests when changing these boundaries. Under unchanged authorization and context constraints, compare the retained serialized prefix and schemas without normalizing away differences; intentional invalidation needs an explicit reason. Prefer deterministic prefix and scan/request-count assertions to provider latency or cache-hit thresholds. The [dated session-cache evaluation](session-cache-evaluation-2026-10.md) records the live serialization regression and measured fix, not current performance guarantees or a new validation run.

Shortening the shared system contract or an ordered tool description such as `shell_run`
intentionally changes the serialized prefix once at upgrade. Subsequent rounds keep the same
contract, schemas and retained turns. Append changes to tool availability instead of editing
the prefix or repeating the full guidance.
Direct-message reminders append to their originating user turns, not the system prefix or
earlier ordinary turns. Their addition changes historical direct-message projections once;
subsequent tool rounds and persisted follow-ups retain the same reminder and serialized prefix.
Shell guidance keeps useful progress, errors and final summaries visible when long-running
commands also save logs, preserving command failure status through pipelines. Tool Guidance
supplies the clarification rule when `question` is available.
The configured language remains stable across tool rounds;
changing it for a later run appends Runtime Guidance. Git review/merge instructions and output
formats are saved with their command turn rather than retroactively replacing historical
command instructions. Updating these contracts changes newly prepared command turns, not
earlier snapshots or the shared system prefix.
Automatic follow-ups
append ordinary turns with host provenance. Workspace occupancy is not injected or inferred
from stored run statuses or file timestamps. Legacy private occupancy metadata is ignored,
intentionally removing that projection from retained prefixes. A stable instruction requires
preserving concurrent changes, checking current files and waiting on tool-confirmed temporary
blockers; it grants no access to other conversations.

## Typed Resource Matchers

Permission matching uses validated typed identities, never labels or free-form string prefixes. [Reusable approvals](tool-permissions.md#reusable-approvals) is the authoritative category/scope reference.

| Resource | Identity and boundary |
| --- | --- |
| Managed file | `session_path`: root, owner-bound session identity, relative POSIX path |
| Computer file | `execution_path`: computer UUID and normalized absolute path |
| Elevated file | `administrator_path`: exact computer/path |
| Navigation | `execution.directory`: computer and authorized directory tree; no file/shell rights |
| Normal shell | Exact command/computer/directory/environment scope; explicit option may choose computer-wide consent |
| Integration | Connection UUID, canonical binding revision and stable resource key |
| Session | Exact eligible owned session UUID; browse/search use a separate collection scope |
| URL | Hash of complete canonical URL; redirects authorize separately |

Verified ordinary files use exact scopes; directories/unknown types explicitly include descendants. A direct parent may be offered as a broader file scope. Sensitive, elevated and exact-action restrictions cannot be widened this way. Write includes ordinary read on the same scope/lifetime; delete and sensitive read are independent. Disabled policy wins over grants. File, shell and navigation grants do not substitute for one another.

The approval card offers `allow_call` (**Einmal erlauben**) as a narrower alternative wherever `allow_once` is available. It resumes only the pending invocation, including its policy rechecks, and never creates a grant. Edited arguments bind only the final validated call. `allow_once` remains run-bound consent (**Für diesen Lauf erlauben**) for existing clients. `allow_session` reuses the same scope across runs until revocation. Sensitive actions retain their exact argument and revision restrictions. Display names do not participate in matching.

### Managed files

`root=files` selects the backend tree; `root=computer` selects ordinary paths on the bound Agent. Internal tool roots remain `session` and `workspace`. File tools resolve relative paths against the chat's `files_directory`, defaulting to its own session. An explicit `session_id` anchors relative reads at that session root. `/Sessions/current` always targets the current session, even inside a project. `change_directory` defaults to the computer; `root=files` selects a personal or current-session folder without changing shell state or granting access.

Media inputs, outgoing mail attachments, Microsoft 365 file inputs, browser uploads and BookStack attachments use the same path rules. They bind the source before file approval and reject foreign session mounts. Session-only download destinations and generated chat attachments remain session-relative. A fork inherits an existing folder in its copied session files, never a personal write destination.

`/Sessions/<id>` and `/Projekte/<project-id>/<session-id>` are virtual mounts. The owner explorer displays titles and can navigate across projects. Model access to other sessions remains read-only within the current project; discovery does not grant file access. Mounts are never passed to a storage adapter. Managed paths behind mounts stay relative and reject traversal. Recursive personal search skips mounts and sensitive descendants.

Other absolute paths use the owner's `personal-storage` setting: local `personal/<user-id>` beside the sessions directory by default, or a configured OneDrive folder. No synchronization, migration or fallback occurs on switch or outage. Saved personal paths, tabs, grants and downloads are bound to a specific storage identity. Writes check expected hashes; OneDrive also checks account, folder, permissions and conditional versions. Personal files have no MatoLoop revision history. The VFS bounds single-file content and cross-store copies to 64 MiB and applicable lower limits. Copying does not remove the original. Moves require the same storage root.

The explorer uses `/workspace` for file operations across all scopes. `/vfs/settings` and `/vfs/directory` select the provider and working directory. File tools and HTTP handlers authorize paths before calling the shared storage operations. Session and computer adapters support streams for large transfers; computer transfers use the same ticket and digest checks in both cases.

Physical session storage is `/data/sessions/<session-id>/{files,revisions}` or `/data/projects/<project-id>/sessions/<session-id>/{files,revisions}`. Session moves retain identity and complete history; foreign references block unsafe move/deletion. Computer bytes are not managed revisions.

Uploads, persistent companions and durable tool outputs share the revision store. A run writes current bytes visible to tools/users, locks affected files against competing changes, and snapshots one final revision per changed file on completion, failure, cancellation or recovery. Unchanged bytes create no revision. Idempotent per-file receipts support final publication. Output descriptors remain private until terminal publication; partial publication must not expose pending attachments as complete.

Deleting a managed file irreversibly purges all revisions and explicitly owned companions. Activation of a retained revision changes current bytes without deleting history. User historical viewers use exact retained bytes; dependency-based OpenSCAD history is source-only. Model reads use current content, not historical bytes. Dirty active-file metadata blocks matching model writes; browser/API saves retain expected-SHA conflict checks.

The optional per-user quota counts built-in personal files, current files, revisions and reserved final snapshots across owned sessions. Lowering it preserves existing reads/deletions but blocks growth. OneDrive, computer files and relational messages are outside this quota. Preview/format/provider limits are independent of the 1 GiB session transfer/upload ceiling; processing may consume more RAM than input size.

Explorer computer copies are user actions, not model tools. `/workspace/copy-jobs` schedules owner-scoped batches independently of the chat and browser. Jobs and single-use transfer grants live in the same backend process as the Agent connections; restarts interrupt them without replay. Local copies require `filesystem.copy.local`. Between computers, `filesystem.export.stream` and `filesystem.import.stream` are required. Missing capabilities prompt an Agent update before the job starts.

Directory listings are hints for batch metadata and name selection. Copy jobs and `/workspace/entries/copy?rename_on_conflict=true` share the same naming rule. Writes remain exclusive; only a confirmed destination conflict permits another attempt. Moves never select an alternative name. Cancellation waits up to 30 seconds for the Agent to confirm the outcome of an in-flight copy. A confirmed publication counts as completed; a missing acknowledgement leaves the outcome unknown.

The backend relays the authenticated PUT to the destination GET through a bounded queue without staging the file. The source supplies a SHA-256 digest before transfer; the receiver verifies size and digest before publishing without replacement. Reverse proxies must allow the requested body size and stream both directions without request or response buffering. Explicit Agent `maxTransferBytes` limits still apply. This does not change model, attachment, or managed storage limits.

`provide_file` publishes an owner-bound reference to original storage, not an implicit import. Tool result attachments are already shown with download controls; their model-facing markers explicitly say not to provide them again in the same response. This marker addition intentionally changes older projected attachment text; within the updated version, markers remain deterministic across tool rounds and persisted follow-ups. After normal authorization and file validation, provision of a managed file already exposed as a ready result attachment in the current run returns `alreadyAvailable` without another file output. Matching uses the session, file root, file identity, revision and content hash, independently of the producing tool. Internal attachments, changed content, other sessions and later runs do not suppress provision. Provision has its own policy and path grants; confidential filenames alone do not invoke the normal sensitive-read prompt. Hard computer zones, ownership and disabled provision still apply. Computer references retain their original computer even after session switches. ZIP downloads reject unsafe/incomplete trees, bound both source and archive output to 1 GiB, and do not promise an atomic whole-tree snapshot.

### Computer execution

Each Agent has home/external filesystem policies (`auto`/`ask`/`deny`), initially auto/ask, plus hard shell-zone switches. Directory choice creates navigation rights, not action rights. File access outside the working directory additionally checks `working_directory.external`. Shell does not use that rule; all inspected target zones must permit it, and incomplete analysis additionally needs the external zone. Ownership, no-follow/no-reparse and sensitive-data boundaries remain.

Linux shell inspection parses before authorization and returns every recognized `requiredCategories` entry. Removal/clearing needs delete; ordinary overwriting is write. Mixed commands need all categories. Known nested shell/container/xargs forms and direct SSH remote commands are inspected within bounds; unresolved operands remain incomplete, not a sandbox. Container and remote paths cannot be verified as host paths. SSH inspection joins remote arguments as SSH does, checks explicit `-i` identity paths locally, stays incomplete and emits no reusable command prefix. Unsupported SSH options, dynamic wrappers and explicit command/forwarding configuration retain write classification; implicit SSH configuration, stdin scripts and custom wrapper scripts are not analyzed. Unknown programs may remain `shell.read`, even with incomplete analysis: this is the accepted [shell tradeoff](architecture.md#matoloop-agent-boundary).

Invalid syntax returns `process.invalidSyntax`; command/enumeration/target limits fail with `process.inspectionLimitExceeded`. Metadata serialization caps may mark extraction incomplete but never skip later recognized mutations or hard paths. Missing required targets retain absolute identities and mark incompleteness; access/link failures remain hard failures. Unsupported ANSI-C path quoting is rejected rather than guessed. Inspection revisions are rechecked immediately before execution; changes require fresh preparation.

Verified real `/dev/null` output and narrowly bounded installed-tool metadata may retain non-mutating classification. Input use and `<>` are not exempt. These exceptions do not grant access or bypass zone/revision/sensitive-data checks. Optional read/write token prefixes cannot authorize delete. Explicit-environment and elevated commands retain exact command/context consent without the computer-wide option.

Each `shell_run` starts a fresh process in the selected directory. `cd`, variables and aliases are call-local; `change_directory` updates persistent session/run state. Personal interactive terminal state never supplies model state. Startup binds the directory through an opened descriptor; executable path validation is not atomic descriptor-bound exec. `timeout` is an optional hard limit in seconds, `0 < timeout <= 3600`, independent of the foreground wait. See [background shell jobs](run-continuations.md#background-shell-jobs) for defaults and existing Agent compatibility. Failure or timeout returns controlled status and bounded output, not an automatic retry. For one-shot shell runs without an explicit environment, stream the beginning and reserve space for the end of both stdout and stderr. Mark an omitted middle; the full stream is not retained. Runs with an explicit environment retain only the beginning to preserve secret redaction at the cutoff. Cancellation terminates the process group best effort; effects remain.

Elevated operations dispatch through the dedicated `administrator.run` path with independent authorization and reinspection. Password input supplies authentication only and never appears in tool arguments/logs. Process output is filtered for injected values and recognized authentication headers before live or canonical publication; transformed secrets are not contained by textual redaction.

An Agent's session scratch subtree is readable by default; `temporaryFilesEnabled` adds writes, not deletion. Plan/Build/Sysadmin enable it. The model is instructed to use it for temporary scripts, logs and intermediate files, including explicit program output paths, unless the user explicitly requests another location; normal permissions still apply. Shell calls can prepare the directory automatically; the model must reuse it when present and confirm it is missing before creating it with authorization. It does not grant other scratch/worktree access or override computer/tool/delegation limits. Older Agents without advertised support get no implicit scratch grant. New required result fields use the general `executionAgent.updateRequired` error; compatible older operations remain usable, without requiring exact version equality.

## History and Request Context

`ContextManager` can index a complete, gap-free checkpoint when committing its receipts. `context_summaries.history_dependencies` stores versioned message references, original positions and tool ownership, not transcript text, credentials, permissions or a second summary. References preserve user and Memory anchors, checklist and skill evidence, usage calibration, media aliases and repository sources. The index is private to the checkpoint; forks and old summaries build their own on use. A cut that requires a run-specific interruption decision cannot be indexed independently.

PostgreSQL triggers invalidate affected indexes in the transaction that changes a covered message or attachment. Appends after the boundary do not invalidate it. Writers share a session-scoped transaction lock. Index construction tries the exclusive lock immediately before commit and skips installation on contention. The first read without an index reconstructs canonical membership. A valid index lets `agent/history_loading.py` query only references and the suffix, then hydrate changed rows. Physical row versions are only for reuse within the same database session. They are never persisted as revision IDs.

Only `ContextManager` accepts a window for the current run. Parallel reviews, unresolved cross-boundary exchanges, nested captures and changed checkpoints can require full reconstruction. Direct result pages resolve their earlier source within the same session and originating run or uninterrupted legacy batch. Hidden rows can break a pairing. None of these lookups authorizes a new read.

During a run, candidates reuse ordered tool projections, independently rendered tool text and JSON character lengths. Tool rendering depends on the post-browser content, computer provenance, media omission and protection mode. Protected rewrites reuse only verified formatting decisions, not the rewritten text. Each variant still accounts for final framing, media and reasoning before rounding the combined estimate once. New requests do not inherit server counts, prices, authorization or restoration mappings. The selected candidate is detached before dispatch. Local reuse neither changes the provider cache key nor guarantees a cache hit.

`grep` accepts regular expressions by default. Use `literal` for plain text or `caseSensitive: false` to ignore case. Choose `output_mode`:

- `files_with_matches` (default): one path per matching file, without text.
- `content`: numbered lines with up to 500 characters centered on the first match where possible. Update the computer Agent for the same limit as session files. `context` adds 0–10 lines on either side. A positive value implies `content` only if the caller omits `output_mode`. Overlaps appear once; `context: true` marks non-matching lines.
- `count`: matching lines per file, not occurrences. Both summary modes require `context: 0`.

`limit` caps hits or files (default 100). Responses include at most 100 rows including context and 50 KiB of search results. `truncated` marks clipped previews, skipped oversized records or incomplete results. The deadline is 30 seconds; Windows checks between filesystem and regex operations. Computer searches and coding profiles require an updated Agent advertising `filesystem.grep.extended`. The new default and description change the native schema prefix once on upgrade; choosing a mode does not change it.

`agent/projection.py` records a rendering version and, for `glob`, `grep` and patches, the directory for shortening computer paths. The model view groups `grep` matches by file and removes redundant command echoes for unedited shell calls and duplicate plain-text JSON in MCP results. It never rewrites older receipts or changes the stored evidence used for paginated readback.

New directory reads use `entryColumns` and one shared `entryPathPrefix` when shorter. Each original path is the prefix plus the row's name. Previews keep whole rows and refer to the original result. Text files never receive this transformation. Successful file operation receipts use compact JSON. Shell results preserve both output channels, even when empty. Discovery removes an embedded MCP source header only when the untrusted result already contains the same source and tool identity. It retains parameter schemas, instructions and connection bindings. Shorter static guidance changes the prompt prefix once on upgrade, not on tool discovery.

New parallel reads, file searches, web searches and shell outputs share a soft budget of about 12,000 estimated tokens. Short results stay intact; the largest share the reduction. Exclude errors, edited arguments, protected readback and tools with custom preview policies. Estimate shares before wire escaping and placeholder expansion; the ordinary request budget still applies. Record the rendering version at capture and per-result limits at dispatch. Older results keep their previous rendering policy.

For protected coding previews, retain complete search rows. Before slicing a text field, scan the full field, exclude intersected spans and verify that protecting the excerpt produces exactly the expected protected text. An unverifiable cut or more than 128,000 combined text characters to scan falls back to a reference and available shell status. The check grants no restoration authority. Only the actual request protects delivered fields and retains transmitted markers.

The latest model-context measurement includes estimated shares of the projected text and tool schemas. Tool calls count toward assistant output in the input history; results count toward their source. Allocate remaining framing, opaque state and media to the residual category, scaling text shares down if necessary. Only aggregate counts go into performance metadata. These estimates are not provider usage or a cost allocation and do not enter the prompt.

With diagnostics enabled, `model.completed.projectedToolCharacters` counts projected result characters by offered name across the **whole request**, including retained results. Dispatch calls count under `call_tool`; other names are grouped under `other`. Compare identical histories, not sums across requests. `tool.completed.resultCharacters` measures one result before projection. For task-level comparisons, check call counts and provider-reported input minus cache reads on each request; missing counters are unknown.

Canonical messages remain complete in PostgreSQL. Each provider request uses a transient projection containing host instructions/persona/profile/project context, the selected summary/checklist checkpoint, authorized Memory, retained history and current tool exchanges. Tool/result pairs remain intact, and the latest user request remains available.

Memory visibility and per-turn envelope replay are defined in [memory.md](memory.md). Automatic snippets can be dropped to fit; all visible pins must fit intact or the request fails safely.

Tool output may be shortened or replaced with exact `session_tool_result_read` references without changing canonical content. That reader accepts only current-session tool messages and fixed pages of at most 12,000 characters, reapplies current visibility/protection, and never executes the original tool. Readers of other sessions retain their own exact session authorization. Search discovery consent does not authorize reading a discovered session.

Fresh successful readbacks in the latest tool batch are fitted before shortening retained exchanges. They deliver content with an advancing `nextOffset` instead of another reference to the same page. Replay uses the captured page and its recorded character limit, not a new read of its origin. Protected pages and expiring references keep their specific checks. With provider pseudonymization enabled, the complete authorized page is scanned before its fitted prefix is sent. A cut inside a protected value advances over the whole value, and `nextOffset` counts source characters, not placeholder characters. If required content still cannot fit, the existing context-window error applies.

Large Webfetch content first uses a 15,000-character head/tail window plus provenance and a retrieval reference. Later fitting shares available space among current outputs; metadata, exit status and truncation remain explicit. Structured envelopes stay valid, but shortened JSON/CSV/XML/NDJSON inside a content string need not be a complete parseable source. Checklist output and credential handling retain their separate protection.

## Compaction

Compaction persists a marked summary of a completed contiguous prefix. It never modifies canonical messages, splits a tool batch, covers pending work or replays effects. An interrupted batch in a past run can be covered together with its recorded results; a partial batch in a live run stays outside the checkpoint. Compaction retains the latest user request and at least two complete current-turn batches when available. Parallel reviews neither start a new turn for the resumed run nor count toward its retained batches, even during overflow recovery. A covered latest request is restored only as a projection anchor, not repeatedly summarized as new history.

Fit new tool output first. When extending a retained tool prefix, use headroom up to the hard input budget before shortening new results. Before the first transport attempt, store the selected preview limit with the original message, not a second copy of its contents. Older results without a saved limit may change once when adopted. Replay delivered previews and readback pages from retained history. A new page request requires current access. Use references instead of unverified text cuts under pseudonymization. Protected readback scans the full authorized page before applying its saved limit. Do not resize recorded previews or fixed readback pages during fitting. If there is no safe checkpoint and protected input will not fit, report context exhaustion. Retained uploads stay at their source turns.

### Generate a handoff

Background drafts and foreground compaction share one summarizer. Try the configured `compaction_model_id` first, then the active chat model if distinct. Without an eligible helper, use the active model directly. Apply the [history and destination rules](#model-selection-and-session-history) to both input paths:

- **Serialized prefix.** On the active model, append the handoff request to the prepared chat projection with schemas, host context, delivered results and encoded media. Never reselect or reopen files. Ordinary foreground compaction first includes all safely completed turns before pending work. If that does not fit, try the shorter prefix ending at the checkpoint boundary. Drafts and provider-overflow recovery start at that boundary. The longer input does not extend checkpoint coverage or remove the retained turns. Historical skills and repeated requests are data, not instructions. Reject tool calls without dispatch. Codex uses separate HTTP requests with the current turn's routing hint only for a matching destination.
- **Fitted transcript.** For a different model, no usable prefix or context overflow, use the chronological model projection, not raw records. Include delivered session and Memory results, large reads, shell-job results, eligible skill results and follow-up replies. Omit separate host guidance and inactive skill results. Keep `secret_input` results and protected pages with a deferred cut reference-only.

Chat preparation shares unchanged rows with the retained view and masks live handles there, not in the active chat. A changed set of live references invalidates local request reuse. For the serialized prefix only, a still-live handle may stay in an unchanged field confirmed on the last completed chat request. The host records keyed digests, not reference text, scoped to the owner, session, provider route, model, privacy binding and, for run handles, run. A restart invalidates the digests. A receipt grants no tool or credential access. Direct projected `secret_input` envelopes may qualify; protected history pages and partial readbacks do not. Apply destination privacy and token accounting to each request. Never inherit restoration rights from the full chat.

Check reused references before a token probe and again on every serialized send, including retries. If a reference expires while a draft is waiting, use the protected text fallback (`references-changed`). Keep that fallback and the retained tail free of handles. Redact temporary handles and known credential UUIDs before publishing previews, returning results to background workers or storing checkpoints. Use expired handles in loaded history only to identify UUIDs for redaction. Hold back possible handle fragments across streaming deltas. The handoff does not resolve references or extend their lifetime.

Build the full transcript only for a text request. Fit it to the model's [request budget](#model-context-settings), protecting the previous `<summary>` and shortening older exchanges first, including the previous checkpoint's `<recent-context>`. For the retained text, read the same projection newest first until the budget is exhausted.

Request one complete structured handoff combining the previous summary and new evidence. Never merge individual sections. Carry forward the task behind short confirmations, not answered questions or superseded proposals. Group repeated results by outcome. Preserve relevant source IDs and distinguish successful tool calls from verified task outcomes. Allow one concise reminder for a missing or malformed handoff. An output-limit finish ends generation immediately without a reminder or model fallback, even if all headings are present. Never reuse a partial draft.

Normal provider timeouts and transient retries apply without an additional wall-clock deadline. External cancellation propagates. On context overflow, refit toward 85%, 70%, 50% and 35% of that model's first rejected text size, not the preceding retry's size. Each generation shares one `max_compaction_requests` budget across input formats and models (default six). If foreground compaction cannot obtain a valid handoff, report `agent.compactionFailed` instead of writing a deterministic fallback.

### Prepare and apply drafts

Interactive chats prepare one summary at a time per session by default. Start up to 60,000 tokens before the trigger, but no earlier than halfway from the first prompt of the current checkpoint cycle to the trigger. Use the latest response on the current provider and model only while at least 30 seconds remain in an assumed five-minute prompt cache lifetime. This is a scheduling heuristic, not a cache guarantee or an expiry time for the draft. If the prompt was too small or the cache was cold, check again after the final answer, even if its measured usage has crossed the trigger. Preparation uses the completed prefix of the request, leaving the answer in the retained history. Unused requests still cost tokens.

Preparation uses the same completed boundaries as foreground compaction, including tool batches within a long turn. It neither changes the run phase nor writes a checkpoint. Hold one draft per session. Appending messages never starts a replacement. Retry a failed preparation only on a newer prefix and stop after two failures in the same cycle.

Store the completed draft on the session. If a write fails, keep the result in memory until checkpoint commit, invalidation or restart. Undo and retry invalidate Memory summaries independently: removing messages after the first retained message preserves the draft. Removing the boundary, trashing the session or disabling background preparation clears it.

At automatic compaction or provider overflow, use the draft or wait for it to finish. Match the previous checkpoint, first active message, first message to keep and covered count. Require a complete, gap-free prefix so no exchange is skipped or split. Keep every message from the second anchor onward. Completed exchanges are append-only: writers replacing covered content must invalidate the draft. Publishing pending attachments and changing replay metadata do not change coverage.

Use the same authorized chat projection for background and foreground summaries. Historical skill results stay in the serialized prefix. The recent excerpt uses the same size limits for skill results as for other tool results. A summary conveys no permission and cannot activate a skill. Select active instructions separately under the [skill access rules](skills.md#runtime-and-connected-computers). A skill revision, model, provider or profile change does not invalidate the draft.

The target budget guides optional recent text and previews, not eligibility. Measure the projected checkpoint and retained history against the hard input budget. If they cannot fit, extend the draft with only the newly covered exchanges as a fitted transcript. Without another safe exchange, request a shorter handoff only if reducing its size can recover the excess. If the retained input alone leaves no room, report context exhaustion. If no valid draft exists, compact normally. Consume a draft only after the new checkpoint commits.

Before ordinary compaction is due, a request displacing media from before the last assistant reply can adopt a ready draft (`media-rotation`) if the estimate including the existing 10% margin reaches the trigger. This is a scheduling check, not an additional token charge. Validate the same boundaries, permissions and hard input budget. Never wait or generate a summary for media rotation alone. If the draft cannot be used, keep the ordinary media window.

With diagnostics enabled, `context.compaction.started` precedes any wait. `context.compaction.idle` reports scheduling after a final answer near the trigger. Each `context.compaction.attempt` records `outcome`, `modelId`, `background`, `durationMs`, `receivedCharacters`, `prefix`, `attempt` and provider-reported `inputTokens`, `cachedInputTokens`, `outputTokens` and `reasoningTokens`. Text attempts report `prefixSkipReason`: `different-model`, `no-prefix` or `context-overflow`. A prefix request alone does not prove a cache hit; missing counts are unknown.

Use `context.compaction.draft` for the decision, reason and token budgets, even when rebuilding tool offers replaces the next request's timings. `started`, `extending` and `shrinking` report work starting; `reused`, `extended` and `foreground` report committed checkpoints with their resulting input size. Check `model.timing` → `contextPreparation` for `backgroundCompaction`, `backgroundWaitMs` (zero for a ready draft), `backgroundSkipReason` and `backgroundDiscardReason` when applicable.

The owner change stream carries a snapshot of background previews on reset and updates only the affected session thereafter. The activity chip shows the partial preview only while preparation is running. Ready and discarded drafts do not appear in the activity strip; an applied checkpoint appears in work history.

### Reuse checkpoints and recover from overflow

A checkpoint is stored assistant history, not provider replay state. Voice and forks can reuse it. Changing models, providers, tool schemas or prompt rendering does not invalidate it. Trust changes or source revocation do not rewrite it. The destination's privacy rules still apply. Legacy checkpoints remain readable regardless of their diagnostics. Reuse grants no access to the original sources. If a later turn needs a current resource list, it requires a fresh authorized lookup.

Compaction intentionally creates a new chat prefix. If it covers the current user message, save that message's ID in the checkpoint header and project it before retained history on follow-ups, with its saved Memory envelope if present. This keeps the prefix stable without changing summary coverage or retrieving Memory again. Older checkpoints without an anchor retain their previous behavior. Measure summary-request cache reuse separately. Record content-free skip reasons and cache counters for the accepted summary.

If the chat provider rejects a request for context size before emitting text, reasoning or a tool-call signal, the run may persist one new checkpoint and resend the fitted request. Recovery uses the same protected history boundaries and never re-executes prior tools. If there is no eligible completed prefix or the resend is also rejected, the run fails with the context limit. A successful response allows recovery again on a later request. Local fitting errors and partial responses do not trigger recovery.

## Model Context Settings

`contextWindowTokens` is effective capacity, with a minimum of two tokens, not a guarantee a request can fit. `contextWindowMode` selects `recommended`, `maximum`, or `custom`. Recommended applies any adapter guidance below the reported maximum; maximum follows the report as it changes; custom is bounded by the reported maximum when known. Discovered models default to recommended. Older saved settings that followed the provider become recommended; manual settings stay custom. Without metadata the initial fallback is 128,000.

`maxOutputTokens=null` means Auto; a strict positive integer is a manual ceiling, not a reservation. Context changes do not clamp or rewrite it. `discoveredMaxOutputTokens` is a nullable provider cap. OpenRouter reports `top_provider.max_completion_tokens`, Copilot reports `max_output_tokens`, and Lemonade uses the smaller valid positive integer from `max_output_tokens` and `max_completion_tokens` when both are present. Copilot's `max_prompt_tokens` is a separate input cap, even when the context window is set manually. Names, context size and generation defaults are not evidence of a cap.

Let `C` be context, `S` fixed safety (default 4,096), `M` optional manual output ceiling, `H` optional provider output cap, and `P` optional provider prompt cap. Omit absent limits from minima:

```text
R = min(2048, M, H)
raw_input_budget(capacity) = capacity * 10 // 11
input_budget = raw_input_budget(max(0, min(C - R, P) - S))
budget_window = min(C, P)
reserve = max(floor(budget_window * 0.15), 16000 if budget_window >= 32000 else 0)
trigger_budget = min(input_budget, max(1, budget_window - reserve))
```

`R` reserves a useful generation turn, not the entire output ceiling. The inverse `10/11` leaves room for a single later 10% increase. All framing, tools, media, Memory and history count. A smaller selected model can require compaction; a protected minimum that cannot fit produces a controlled error before generation.

Every whole-request fit uses local `ProviderService.prepare_request`, the same media, privacy, continuation, schema conversion and serialization as completion, without credentials or transport I/O. To decide compaction, a copied projection shortens current tool bodies while retaining unavoidable metadata; canonical content is unchanged. Each turn retains only its latest prepared candidate with request-local restoration state.

Text-only compatible Chat Completions may calibrate through the same provider's `/tokenize` endpoint: at most three bounded, no-redirect counting requests per model turn. Counts are keyed to prepared payload and provider binding. Failures back off; logs record the HTTP status, invalid count or exception class, not the endpoint or payload. If the final count exceeds the input budget, retry context fitting once with the measured count before rejecting the request. A server count or usage-calibrated estimate for the exact prepared input replaces `I` below:

```text
I = max(projection_budget_estimate, raw_final_serialized_estimate)
guardedI = ceil(I * 1.1)
output = min(C - S - guardedI, M, H, Q)
```

`Q` is an optional helper ceiling. Safety and proportional margin apply once. Generation fails if `guardedI + S` exceeds a known `P`, or if the output allowance is nonpositive or below the required reserve. The provider boundary does not recursively compact. When `M`, `H` and `Q` are absent, compatible transports omit output-limit options and let the provider apply its default. A present limit is reduced to fit. Codex always omits generation options.

Text uses the configured character/token ratio; binary/base64 is not counted as ordinary text. Each image reserves 2,048 input tokens; audio/video and unknown opaque continuation reserve 8,192. Native documents reserve the extracted text estimate plus 2,048 per PDF page, with a floor of 8,192 per file. When the media window or context budget excludes a document, the upload can still supply a verified text excerpt within the remaining budget. Only successfully prepared documents suppress new excerpts.

For replayed Responses reasoning, use the source response's valid reasoning usage plus framing, including in protected requests. Without usage, estimate from encrypted length excluding encoding and envelope overhead. Neither the count nor the estimate is sent to the model. These are estimates, not tokenizer guarantees or hidden output caps. Large media/templates may still need manual ceilings or fail upstream.

For a serialized handoff, split `I` into measured input and estimated growth. Use the last included assistant's input usage only on a matching model, provider, source history and media binding. Apply the 10% margin to calibrated growth alone, including the handoff instruction. Without a usable sample, foreground compaction can count the protected request within the existing probe budget, reserving the last probe for chat. Otherwise guard the entire estimate. Fixed safety and provider caps still apply.

Helpers keep explicit ceilings: titles start at 2,048 with one repair up to 4,096; the model connection test uses 1,024. Compaction asks for a concise continuation summary. Its output allowance is bounded by the summarizer's model limit (32,000 tokens if unknown), the free space in its request, and the space available beside retained history in the next turn. Plan for up to 16,000 output tokens within this allowance. On small models, target half the window after safety, with a 2,048-token planning floor. If neither serialized prefix leaves that room, fit the transcript instead. To preserve the checkpoint and latest exchange, the fitted request can use a smaller allowance down to 256 tokens or the effective ceiling if lower. Transport, manual and provider limits still apply. Compaction disables reasoning when the model profile supports it, including when discovery supplies the available reasoning levels for a known model. Auto allocation does not itself select reasoning or thinking behavior.

When server counting is unavailable, Chat Completions and Responses can budget from the latest saved input measurement plus estimated growth, including across runs. Scale positive growth by the measured-to-estimated ratio (clamped to 1–2). The previous measurement is a floor, not an exact count for the next request. The API, provider route, privacy binding, estimation ratio, checkpoint and ordered source-message prefix must match. Only text-only samples can cross models.

For media, require the same model and the complete ordered selection of verified inputs, including their positions, formats, file revisions and source digests. Even an image appended after the old prefix invalidates calibration. Changed, removed or unavailable media use the raw estimate. The sample stores only counts, a version and a digest; it neither authorizes replay nor bypasses media validation. Budget margins and provider overflow recovery are unchanged. `contextPreparation.usageCalibration` records whether the sample applied. `context.compaction.started` records the decision's estimate, trigger and reason without storing prompt contents.

A non-null `compaction_trigger_ratio` replaces the automatic reserve calculation: scale `C` and `P` by the ratio before applying the existing input budget formula. For ChatGPT Codex, the provider catalog's `context_window` is the recommended window and `max_context_window` is the maximum. If the recommendation is missing or not lower than the maximum, use the maximum when present. Other adapters keep using their reported context limit. A user override cannot exceed a known maximum. Diagnostics report `server`, `server-calibrated`, `usage-calibrated` or `estimate` separately from actual usage, and distinguish computed `allocatedOutputTokens` from actual `transmittedMaxOutputTokens`. They do not prove a provider enforces a local allowance.

Fit new tool results before sending and reuse their recorded representation on later requests. Within a turn, reuse bounded, deterministic tool-result rendering for identical authorized text and rendering inputs. History assembly, replay checks and protection still run on each request. Preview references point to the stored result; paginated readback preserves the next offset. Legacy results without a recorded preview can be adopted once, and previously stored omission markers remain readable. Under context pressure, move to a summary checkpoint instead of shortening already recorded results or readback pages. Keep recent turns where possible. If a retained completed turn would otherwise prevent the next request from fitting, advance the checkpoint toward the current user message without cutting an unfinished tool exchange. The checkpoint contains `<summary>` and, when it fits, `<recent-context>` with up to 15,000 estimated tokens of projected text. If the required context still cannot fit, report the context limit.

### Token usage accounting

User-owned chat completions and helper requests record one durable entry per transport attempt on a best-effort basis, independently of message and diagnostic retention. The record contains the owner, time, provider and model identifiers, purpose, optional session/run identifiers and normalized provider-reported token counts; it contains no prompt or response. A completed response updates the attempt before response processing. Accounting errors are logged without replacing provider results or errors. Failed requests and interrupted or still-pending attempts have unknown usage; a provider may omit individual counts even on success. Never substitute context-fit estimates for reported usage or add cached and reasoning subsets to the totals.

The personal statistics endpoint filters by the authenticated owner; the instance-wide endpoint requires an administrator. Session deletion retains usage, account deletion removes it. Records begin at deployment, not retrospectively. Separate image generation, speech, Realtime and embedding transports are not fully covered. These statistics are not billing data and do not enforce budgets.

`GET /sessions/{session_id}/statistics` aggregates the owner's recorded, completed chat-model attempts, optionally filtered by the selected model and provider. The cache hit percentage divides cached input by total input across attempts reporting both comparable counts. An explicit zero counts as a miss; missing measurements do not affect the rate. The context indicator uses the latest valid estimate attributed to the selected model and provider. Older measurements without that attribution are not matched by name.

Session statistics show gross input, cache reads (a subset of input), input without cache hits and cache writes separately. The uncached total is available only when all included attempts report comparable input and read counts. Missing counts appear as a dash; cache writes are not added to gross input.

Codex account quota is separate from session tokens. The provider quota endpoint returns only the included usage windows reported by Codex, for personal credentials or shared credentials viewed by an administrator. The short-lived, credential-revision cache also accepts quota from model responses. If a response has no quota, a throttled lookup runs in the background without delaying the response or changing prompt cache keys. Quota changes invalidate the provider's display across sessions through the owner-scoped event stream.

### One-Time Auto Migration

Revision `49e718887770` resets existing model output ceilings to Auto, including manual/legacy values, without a backup. Downgrade removes later ceilings rather than recovering old ones. Context/reasoning and other settings remain unchanged. Operational steps are in the [upgrade guide](user/aktualisierung.md#modell-ausgabelimits), not in routine configuration instructions.

## Acceptance Tests

Executable backend tests, rather than a duplicate prose case inventory, are the acceptance reference:

- [Restart lifecycle](../apps/backend/tests/test_harness_restart_contract.py)
- [Permission boundaries](../apps/backend/tests/test_permission_policy_contract.py)
- [Context fitting and compaction](../apps/backend/tests/test_context_manager_contract.py)
- [Native child lifecycle](../apps/backend/tests/test_native_subagent_integration.py) and [read-only child sessions](../apps/backend/tests/test_subagent_session_integration.py)

Use [supported development checks](development.md#checks-migrations-and-evaluations). Opt-in PostgreSQL child coverage uses:

```bash
./scripts/dev.sh test backend --subagent-db tests/test_native_subagent_integration.py tests/test_subagent_session_integration.py
```

## Coding comparison reports

`./scripts/eval.sh coding-comparison` compares existing MatoLoop metadata with an OpenCode export. Versioned JSON/Markdown retain source hashes, identity and comparable metrics. Quality remains unknown without independent checks from both artifacts; duration, tokens and self-reports do not prove correctness. Raw reports stay under ignored `data/`; publish lasting conclusions as dated evidence, separate from current contracts.

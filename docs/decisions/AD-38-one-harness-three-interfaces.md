# AD-38: One harness, three interfaces, and the follow-through John can prove

- **Status:** adopted by Rodrigo on 25 November 2026 (H1c, commands across the three interfaces,
  and H1a-2, an owner without Telegram, are merged on the integration branch), after a readiness review the same day (seam
  table rewritten, R5 split, slices split and re-ordered, overstated claims corrected). His answers:
  adopt the record; the orchestrator builds the app server's routes and the harness side, Andrei the
  screens on the API contract; merge `integration/john-app` into `integration/teacher-improvements`
  as part of H0. H2a (the terminal as a client of the running harness, `beside_run` retired) is
  built on `slice/h2a-terminal-client`; its review and merge are pending (30 Nov 2026). H2b (one
  activity stream) and H3 (`/stop`) are built on `slice/h2b-h3-activity-and-stop`; review and merge
  are pending (1 Dec 2026).
- **Owner request, in Rodrigo's words (25 Nov):**
  1. "I want John AI to work like this: the same harness with 3 different interfaces, the cli,
     telegram and the app. The app shouldnt be separate from the cli and telegram, just an easier
     way to visualise memory and information and communicate with john AI."
  2. "Review and make strong improvements to the harness, compare it with hermes. [...] its very
     important that this project has something that separates it from hermes and other agentic
     frameworks and it should have something better than hermes."
- **Background:** the Hermes comparison of 18 November
  ([hermes-comparison-2026-11-18.md](../delivery/archive/hermes-comparison-2026-11-18.md), sections 3.8,
  3.9 and 5), the proposals of the same day (sections 1.4 and 4), AD-36 (the app) and its handoff
  note `docs/slices/APP-handoff.md` on `integration/john-app`.
- **Amends:** AD-36 section 4 (chat and approvals), the APP-handoff "Chat in the app" and
  "Approvals and confirmations" sections, and proposals 1.4, as section 4 says.
- **Unchanged:** action policy; the exact one-use approval (action ID, payload hash, nonce); the
  channel binding of confirmation and button tokens (AD-30 12.2); owner identity from a trusted
  transport; taint and held edits (AD-30, D4.20); no model-facing schedule, URL, recipient or
  capability; no hosted fallback; one writer and one GPU queue; `TrustedChannel` values (the app
  keeps acting as `cli`, AD-36 section 3).

## 1. One harness

The harness is the `john run` supervisor: one store and writer, one worker, one model queue, one
chat agent configuration, one command router, one outbox, one set of view models. The terminal,
Telegram and the app are **interfaces** onto it. None of them owns logic for tasks, memory,
approvals or chat.

### Where it is not one harness today

The conversation log is already one per owner: sessions, `recent`, `related`, `/new` and
`/forget chat` all key on the owner, not on a chat (`memory/conversation.py:176-192`, `:471-522`,
`:910-939`). What splits John into three products is everything around the log:

| Seam | Today | Gap |
|---|---|---|
| The terminal while `john run` runs | (H2a, built) a client of the app API; before: refused with `RUNNING_LINE`, or in hosted mode (`beside_run`, AD-34) answered from a second process | refused, or a second model user beside the supervisor |
| The chat agent | the supervisor builds one agent from the Telegram adapter (`ops/runtime.py` `_chat_agent_for`); the terminal builds its own in-process `CliAsk` bound to `CLI_CHAT_ID` (`cli/ask.py:186`, `:205`) | two agent constructions; tools take the chat ID at construction (`agents/chat_tools.py:175`, `:216`, `:1022`, `:1031`, `:1658`; `agents/chat_flights.py:142`; `memory/travel_preferences.py:157-171`) |
| Which questions the supervisor answers | `_fresh_questions` and `_answer_expired` exclude `CLI_CHAT_ID` (`ops/runtime.py:2112`, `:2339`; `conversation.py:714-780`) | a terminal or app question routed to the supervisor would never be answered, or would get Telegram's stale apology |
| Where a reply goes | `_answer` delivers through the Telegram outbox, then sends private lines, confirmations, held edits and typing (`ops/runtime.py:2365-2444`) | no route for a reply asked from the terminal or the app |
| The ask path | needs a paired Telegram channel (`_ask_step` calls `_need(self._channel)`, `ops/runtime.py:2168`; `_owner_first` returns early without it) | an owner who uses only the app or the terminal gets no answers |
| Held edits and sites confirmations | the in-memory `ConfirmationBook` binds to a channel string and chat (`channel/edit_confirm.py:87`, `:383`; `cli/local_channel.py:266`; `web/commands.py:73`) and other `"telegram"` books (`ops/runtime.py:2265`, `channel/tap_handler.py:528-591`, `channel/inbound.py:507`, `workflow_switch.py:79`, `tools_commands.py:63`) | a change held in one interface cannot be confirmed in another; a restart forgets it |
| Exact approvals of background proposals | spendable once from any deciding channel (`_DECIDING_CHANNELS`); the clear code exists only in the unsent notice; `reissue` is CLI-only (`actions/approvals.py:141`) and the terminal reads stored unsent notices (`channel/cli.py:161-184`) | an app holding the CLI context could reissue and approve in one request, so "type the code" would become one tap |
| What the model is told | `chat_context._channel_text` knows only the terminal and a provider-name map (`agents/chat_context.py:133`, `:540`) | the model is told an app turn came from Telegram |
| Reply language | taken from Telegram's per-message language (`ops/runtime.py:2347-2352`) | an app or terminal turn has none |
| Typing and held-reply retry | Telegram only (`TypingPort`; `_retry_undelivered`, `_redeliver`) | nothing comparable for the others |

### Rules

- **R1. One conversation, one agent configuration.** Every owner turn and reply stays in the one
  owner-wide log. Each interface keeps its own resource ID for its turns (the Telegram control chat,
  `CLI_CHAT_ID = "john-cli"`, and a new `APP_CHAT_ID = "john-app"`), so the interface of a turn is
  derived from its `source_events.resource_id`; a reply's interface is its question's. The
  supervisor runs **one** chat agent configuration and gives each turn the chat ID of the interface
  that asked, as `CliAsk` already does for the terminal; owner-authored tasks keep the resource of
  the interface they were made in (no change to DR1a-2's erasure view). Erasure, retention and
  `/new` stay owner-wide.
- **R2. The reply goes where the question came from.** A question from the app is answered in the
  app and a question from the terminal in the terminal; neither is ever sent to Telegram, and the
  stale-question apology goes only to the interface that asked. A terminal or app reply is a local
  read of the stored turn, not an outbox effect. Proactive messages (notices, reminders, briefings)
  keep going to Telegram; the app and the terminal can read them.
- **R3. One turn at a time per owner**, whichever interface asked, through the supervisor's stored
  question path (`record_owner_message`, `wake_ask`, `_ask_step`) and its owner-first queue. The ask
  path works without a paired Telegram channel. App polling never counts as an owner question.
  A second question is queued, not refused (H0 clarification 5).
- **R4. One command grammar.** Every command of the `OwnerRouter` grammar works the same in all
  three interfaces: the same reply and the same refusal category, proven by a parity test over
  three interfaces. Setup commands that only make sense in the terminal (`onboard`, pairing,
  `doctor`, skins) stay there. Two named exceptions: the app refuses a pasted `/approve` line (H0
  clarification 4), and in every API session (app and terminal) the commands of S2 and N3 are held
  for the app confirmation code.
- **R5. Approvals and confirmations across interfaces.** Three mechanisms, three rules:
  1. **Exact approval of a background proposal** stays the one-use `/approve <id> <hash> <nonce>`,
     decided once whichever deciding interface spends it. The app never reissues: the server issues
     an app confirmation code bound to the action ID, the payload hash and the app session (short,
     two-minute life, used once); the owner reads it on the approval card and types it back; only
     then does the server submit the exact approval through the router (how: H0 clarification 1).
     `reissue` stays out of every app request path. No interface gets a one-tap approve for these.
  2. **Button and confirmation tokens** stay bound to the channel that issued them (AD-30 12.2).
     Each interface issues its own token for the same action; a new issue supersedes the old one;
     the action takes one decision, so a decision in one interface ends the others. The app and the
     terminal both act as `cli`, so the channel alone does not tell them apart: a token or code
     issued for the app is also bound to the app session, in `pa.appserver`.
  3. **Held edits and sites confirmations** bind to the owner and the held change, not to a channel
     string, so a change held in one interface can be confirmed in another, once.
- **R6. One set of view models.** Every app screen renders a view model the terminal also renders
  as text and Telegram as its short form. New information gets a view model first.
- **R7. The terminal joins the running harness.** While `john run` runs, the terminal posts its
  question through the harness's local API (the loopback server of AD-36) and shows progress and the
  answer. Its session is labelled `terminal` by the server at redeem time, from a terminal login
  slot separate from `john app`'s (so one never replaces the other's code), never from a request
  field. When the API is unavailable (the app server disabled, the port taken, starting up) the
  terminal says so in one typed sentence. `beside_run` (a second hosted process) is retired: there
  is never a second model user. When `john run` is not running, the terminal works alone, as today.

### H0 clarifications (25 Nov 2026)

The integration owner decided these after the H0 contract commit (`c29f9de`) listed the gaps. The
API contract (`docs/slices/APP-api-v1.md`, "AD-38 additions") follows them.

1. **The exact approval from the app (R5.1).** The clear nonce is kept only while the approval
   request is unsent; after that the database holds only its hash. So the app approves through
   "the exact approval":
   - ~~while the request notice is still unsent and `_verified_line` confirms it, the stored
     `/approve` line;~~ **superseded by APP-api-v1 server note 8 (S0, D6):** the stored-line path
     and the `line:` audit are removed; the exact approval is always the token below;
   - the one-use token in the AD-30 12.2 button form, bound to the action ID, the payload hash,
     the owner and the channel, **minted and spent in one writer transaction at the last check**
     (corrected by S3). There is no standing token: asking for a code supersedes nothing, and
     Telegram's Confirm and Cancel keep working until one decision is recorded.

   The `ApprovalService` entry point for `cli` in exact mode is H1b's change to
   `actions/approvals.py`, owned by the orchestrator; it takes a proof object only the app-code
   verifier can build. The one-use and payload-hash rules are unchanged. This is the approval
   AGENTS.md describes as "typed or given by the one-use button token".
   **For the app, the "one-use button token" of AD-30 12.2 is the app confirmation code, bound to
   the session (the owner's own, and the app's channel), the subject (the action) and the digest
   (the payload hash); the in-transaction `confirmation_tokens` row is only its audit record.**
   AGENTS.md stays unchanged.
2. **Where H0's pieces live.** `OwnerInterface` is in `pa.core`. `APP_CHAT_ID` and `interface_of`
   (a turn's interface from its `source_events.resource_id`) are in `memory/conversation.py`,
   because `pa.core` cannot import `memory`. `Turn` has no resource field, so `Turn.interface`
   comes with H1a, when turn reads join `source_events`.
3. **Channel binding does not separate the app from the terminal (R5.2).** Both act as `cli`, so
   the binding of an app token or code to the app session is done in `pa.appserver`.
4. **A named exception to R4: a pasted `/approve` line in the app.** The app refuses it with
   `permission_denied` and a sentence saying to approve with the code on the approval card; the
   line is not run, logged or stored. Accepting it would put a nonce in a request body, sent as
   plain HTTP from a phone on the home Wi-Fi (AD-36 section 3, known limit). The terminal keeps
   accepting it.
5. **One turn at a time is a queue (R3).** A second question from the app or the terminal is
   stored and queued, as Telegram's are, and never refused for being second. It is answered in
   order, and its state is `queued` until then. Only the shared hourly cap refuses
   (`rate_limited`).
6. **Minimal replies.** In the app, approval and confirmation cards always show the code-rendered
   preview (typed parts rendered from the stored payload, never model prose; S6), even with
   minimal replies on: the owner never approves or confirms unseen. Chat replies are shown whole,
   as the terminal session shows them; command replies follow minimal replies (S7).
7. **The terminal's commands (R7).** While `john run` runs, the terminal's commands go through the
   same chat route as its questions. Terminal-only verbs (`reissue`, approving by ID with the
   code's last characters, the setup and admin verbs) stay in the terminal's own process.
8. **Open for H1a: an owner with no Telegram.** `record_owner_message` stores a turn on a control
   connection and refuses when none is available, while R3 says the ask path works without a
   paired Telegram channel. H1a decides which control connection app and terminal turns use for
   such an owner. This is not part of the frozen contract.
9. **Held changes across interfaces (R5.3).** A held edit, a calendar write and a skill undo are
   confirmed with a tap and the change's digest. A change that widens what John reaches or keeps,
   or erases (a site change, a workflow switch-on, a skill write, a source disconnect, and the
   commands of S2), needs the app confirmation code instead: for a site change that is the app's
   form of Telegram's type-the-code-back (D5.7) (corrected by S2). Surviving a restart is
   optional.
10. **The contract's additions stay:** the conversation history, the approval card, deny, and the
    `interface` fields of `/me` and of the session answer.

**Security review of the H0 contract (25 Nov 2026, all twelve points accepted by the integration
owner).** Each is written out in the contract's "AD-38 additions"; one line each here:

- **S1.** Every session records `origin` (`loopback` or `lan`, set by the server); a `lan` session
  is read-only plus chat questions until TLS is pinned at pairing, refused with `403
  permission_denied` by code.
- **S2.** Site, workflow, skill-write and source-disconnect confirmations, and in every API session
  `/forget chat confirm`, `/skills enable`, `/skills learning on` and `/sites *`, need the app
  confirmation code: a second named exception to R4 (made a rule by N3). The tap stays for edits
  and calendar writes. **H1b-C (30 Nov 2026):** a calendar Yes (a `confirm_token` action) is a tap
  kind, but `answer_confirmation_here` still takes a proof, so no caller approves on an ID and a
  hash alone: the app's route builds a tap proof (`ProofVia.TAP`) after it checked the
  authenticated loopback session, the live item and the client's digest. That proof records a
  tap, not a spent code. A `code` kind and the exact approval of a background proposal accept only
  a spent code (`ProofVia.CODE`); `approve_exact_by_code` raises on a tap proof.
- **S3.** The approval token is minted and spent at the last check (no standing token, nothing
  superseded by asking for a code), through a method that takes the verifier's proof object and
  has one caller; mode separation and a behavioural `reissue` spy are tested.
- **S4.** Locks around `ConfirmationBook` redeem and the app-code store, with concurrency tests;
  an identical retry by the same session is answered with `repeated: true`, not 409.
- **S5.** A structural secret-shape check (like detect-secrets, not language routing) refuses
  approve lines, bare `sha256:` hashes and `/sites confirm` lines before anything is stored or sent
  to a model; idempotency records keep no command text. Since H1a (29 Nov 2026) there are three
  shapes: the whole `/approve` line (so the one-use nonce is hidden with its hash), a bare hash,
  and the `/sites confirm` and `/sources confirm` codes. They match in any case and with any
  whitespace, and a secret-shaped line keeps no replay record, not even a digest. **APP-4 start
  condition:** before any `lan` listener opens, `lan` turns must be fenced in `recent` and
  `related` recall, and the owner's-own-words validators (`owner_profile._own_chat_message`,
  `notes`, `memory_index`) must exclude them as the owner-facts pass and the skill learner already
  do.
- **S6.** Previews are typed parts (`fixed` or `quoted`, with `origin` and `altered`), rendered at
  read time from the stored payload; every provider field is in the preview or fixed by code.
- **S7.** Command replies follow minimal replies; a repeated command gets `repeated: true`, distinct
  from a refusal.
- **S8.** App and terminal together get at most 10 of the 20 hourly questions and 5 queued turns,
  each session at most 20 `POST`s a minute; polling is outside every cap.
- **S9.** The guard caps received body bytes (chunked too) and times out a body read after 10 s;
  turn reads require `role = 'owner'`.
- **S10.** Terminal sessions end after 12 hours idle and 24 hours in all; transport message IDs
  carry an `app:` or `terminal:` prefix.
- **S11.** Codes come from `secrets.choice`, one live code per subject and session, at most 5 per
  session, purged on a decision, a deny, expiry or sign-out, the hash never serialised; the stored
  line only after `_verified_line`.
- **S12.** Erasure purges the book and the code store; the confirmation kinds are complete; a tool
  needing a confirmation the asking interface cannot show returns a fixed "unavailable here".

**Re-check of the security fixes (25 Nov 2026, accepted by the integration owner).** One line
each; written out in the contract:

- **N1.** (Amended by AD-39: a write signed by a paired device acts as a loopback write, and an
  unsigned network write is refused before any route.) A turn asked from a `lan` session records its origin and runs with every write tool
  answering "unavailable here", whatever its taint (clean owner turns otherwise write the calendar
  directly, AD-30 5.2, and edit tasks and notes without a hold, D4.20). The owner-facts pass and
  the skill learner skip `lan` turns. A chat-route row and H1a test items cover it.
- **N2.** Quoted preview parts that reach a provider or the store are never cut by the server: the
  whole value up to the field's own maximum, folded by the app only with "show full". `origin` is
  the least-trusted provenance (`third_party`, then `model`, then `owner`).
- **N3.** Exception 2 is a rule: every command whose Telegram flow issues a confirmation-book code
  is held in an API session (`/sites add|remove`, `/sources disconnect`), plus the named S2
  commands and `/sources include-sender`. `/sources confirm <code>` joins the secret shapes.
  The forget previews and the narrowing tools commands run at once; `/memory forget <id> confirm`
  and `messages confirm` are held `command` items (H1b D4, amending this sentence). `workflow_on` and `skill_undo`
  items come from background steps.
- **N4.** App and terminal approvals write the interface into `provider_message_id` (`app:` or
  `terminal:`, then the path), never `button:<digest>` alone.
- **N5.** The terminal holds exception-2 items and uses the app code, never a book code. A code
  request on an answered item is `409 already_decided`. `repeated` marks a replayed first outcome,
  even a refusal. A repeated confirmation answer replays only for the same `answer`.
- **N6.** The "already answered by this session" record is in memory; after a restart a retry gets
  `409 already_decided`, which is safe.
- **N7.** "A terminal with no person at it" is the terminal client's own statement, friction rather
  than a server-enforced condition.
- **N8.** The `client_id` record is keyed by (interface, `client_id`).

## 2. What separates John from Hermes and other agent frameworks

**Hermes runs what it is told, or what a job it was given polls for. John notices what other people
expect of the owner, follows it through, and can show every step.**

| | Hermes and general agent frameworks | John |
|---|---|---|
| Where work comes from | the user's prompt, cron jobs (written by the user or the agent), an opt-in important-mail blueprint | the owner's selected conversations: a commitment in a WhatsApp chat or an email becomes a tracked obligation with the quoted evidence and a resolved date, with no prompt |
| What "done" means | the run ended; Hermes records no obligation | an extracted obligation closes only on a receipt read back from the provider (the schema refuses a closed row without one); a finished run is not a finished obligation; a task the owner made follows the owner's own closure |
| Approvals | `once`, `session` or `always` per command pattern | bound to the exact payload hash, used once; third-party "approved" is data |
| What the user can ask | logs, sessions, a delivery ledger | today `/why` for a task (its evidence, history and actions); with H4, the whole trail; with H5, where every memory item came from |
| Forgetting | delete a memory file | today, erasure that reaches derived stores (index, digest lines, stored replies) by trigger; with H5, a per-store preview before it runs and a read-back after |
| Proof that it works | demos | an evaluation designed for proactivity (detection precision, timely recall, on-time closure); with H6, its first numbers on the local model |
| Where it runs | needs at least a 64k context (`MINIMUM_CONTEXT_LENGTH = 64_000`) | a 4B local model with an 8k context, every prompt counted before it is sent (over-counting rather than under-counting); the hosted Claude model only by opt-in (AD-34), never as a fallback |

Hermes has not built an obligation ledger, a payload-bound approval or a receipt-closed task, and
its design does not lead there. The better-than-Hermes feature is the **follow-through trail**
(H4): for any task, the chain from the message that created it to the receipt that closed it,
including every role that ran on it with calls, seconds and outcome, the same in all three
interfaces. Roles that keep no run record today (chat, owner facts, skill learning, briefing) are
named in the trail as such, never invented.

## 3. Harness improvements

| ID | Goal | Allowed paths (indicative) | Depends on | Contract (orchestrator) |
|---|---|---|---|---|
| H0 | Merge `integration/john-app`; `OwnerInterface` (`telegram`, `terminal`, `app`) in `pa.core`; `APP_CHAT_ID` and `interface_of` (a turn's interface from its resource) in `memory/conversation.py`; the R5 app confirmation code in the API contract (`docs/slices/APP-api-v1.md`); the handoff updated | `pa.core`, `memory/conversation.py` constants, docs | adoption of this record | this is the contract; no migration |
| H1a | Routing: `Turn.interface` from the turn's resource; questions selected and answered by interface (`_fresh_questions`, `_answer_expired`, `unanswered`), no Telegram send for terminal or app turns, the ask path without a paired Telegram channel, one agent configuration with the turn's chat ID, `_channel_text` naming the interface, a reply read by turn ID in the API, the language from the transport | `ops/runtime.py` (ask section), `memory/conversation.py`, `agents/chat_context.py`, `appserver/api.py` (chat routes) | H0, MEM-1 merged | none |
| H1b | Confirmations across interfaces (R5.2, R5.3): held edits and sites bound to owner and change; the app's exact-approval code; `reissue` unreachable from the app | `channel/edit_confirm.py`, `channel/tap_handler.py`, `web/`, `appserver/` | H0, TV2-a merged, after H1a | S0: `actions/approvals.py` (three methods, the proof and the refusal enum), APP-api-v1 notes; no migration. Split into H1b-A to H1b-D. |
| H1c | Parity test on three interfaces, and the app's command path (`LocalOwnerChannel` inside the supervisor) | `tests/integration/test_command_parity.py`, `appserver/` | H1a | none |
| H2a | The terminal as a client of the running harness (R7): `john` and `john ask` through the API, the terminal login slot, the typed refusal when the API is unavailable, `beside_run` retired | `cli/lazy_ask.py`, `cli/ask.py`, `appserver/auth.py` | H1a | none |
| H2b | One activity stream: code-written stage lines from run and episode records ("reading your calendar", "drafting the reply") to the interface that asked | `appserver/`, `ops/runtime.py` | H1a, H2a | none |
| H3 | `/stop`: ends the owner's turn at the next model-call boundary, never during a dispatch claim; recorded as a fixed chat plan outcome, with no change to `RunStatus` | `ops/runtime.py`, `agents/chat.py` | H2b | none |
| H4a | The follow-through trail as one view model per obligation (source events, link history, revisions, runs with role, calls, seconds and outcome, steps, proposals, approvals, dispatch attempts, receipts, closure); `/why` renders it in the terminal and Telegram | `obligations/trail.py` (new), `channel/commands.py`, `cli/views.py` | TV2-a merged | none |
| H4b | The trail as a timeline in the app | `app/` (Andrei) | H4a | none |
| H5a | Explain and forget: every memory item names its sources; a per-store dry run of what erasure will reach, before it runs, in all three interfaces; a read-back afterwards | `db/retention.py`, `ops/memory_view.py` | MEM-1 merged | migration 041 (two views) |
| H5b | Forgetting a note offers to forget the owner message it came from (MEM-1 security finding M1) | `memory/notes.py`, `agents/chat_tools.py` | MEM-1, TV2-a merged | none |
| H6 | Evidence: the development evaluation on the local model (the conditions marked ready; the planner condition later), numbers in `john status` and the app | evaluation (read), status view | owner gate: the integration owner's GPU run | none |

**Order.** DR1a-2 part A, then part B, then TV2-a (the DR1a-2 brief's order); MEM-1 and TV2-b
merge as soon as their reviews pass. Then H0. Then H1a; H1b and H1c after it; H2a, H2b and H3 in
that order. H4a after TV2-a; H5a after MEM-1; H5b after TV2-a. H6 whenever the GPU is free. H1a,
H1b, H2a, H2b, H5a and H5b each get a security review; H3 one too.

**Who builds what.** The harness side, including the Python routes in `src/pa/appserver/` and the
supervisor wiring, is the orchestrator's (integration owner). Andrei owns the screens in `app/` and
builds them on the API contract (`docs/slices/APP-api-v1.md`). Andrei is told of section 4 before he
starts any chat or approval screen.

## 4. What this changes in earlier records

- **AD-36 section 4 (Chat).** "The supervisor's own chat turn on the owner's control conversation"
  now means R1 and R2: an app question is an owner turn with the app's resource ID, answered by the
  supervisor's one agent configuration and read back by the app.
- **AD-36 section 4 (Approve).** Replaced by R5.1: the app's own confirmation code, never a reissued
  nonce.
- **APP-handoff, "Chat in the app".** Keep a separate `APP_CHAT_ID` as the app's resource, but no
  second agent construction: the supervisor's one configuration takes the turn's chat ID. Items 2 and
  3 (keep the reply out of Telegram, no Telegram apology) become R2. "Name the channel" becomes H1a.
- **APP-handoff, "Approvals and confirmations".** The app confirmation code it proposed is adopted
  (R5.1). Held edits move to an owner-and-change binding (R5.3).
- **Proposals 1.4.** Option (a), through the local API AD-36 already added, instead of a separate
  pipe.

## 5. Decided by Rodrigo (25 November 2026)

1. The record is adopted.
2. The split of work in section 3 stands: the orchestrator builds the app server's routes and the
   harness side, Andrei the screens on the API contract.
3. `integration/john-app` is merged into `integration/teacher-improvements` as part of H0, so the
   harness slices and Andrei's screens build on one branch. Andrei keeps working on
   `integration/john-app`; later merges carry his work over (a trial merge on 25 November was clean).

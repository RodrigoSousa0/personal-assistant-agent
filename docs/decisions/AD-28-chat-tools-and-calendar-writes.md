# AD-28 — Chat tools and calendar writes: the model picks the tool, code owns every value

> **Superseded in part by AD-30, 2 November 2026.** Sections 3 to 5 are adopted and shipped in
> D4.15: the `calendar_create_event` capability, the live writer and the consent scope. Sections
> 1, 2 and 6, and the "What stays forbidden" bullet on profile and skill edits, no longer hold
> for owner chat. "No approval by prose" stays. What changed:
>
> - **Direct owner-chat writes.** A calendar create, move or delete requested in an authenticated
>   owner chat turn runs directly, with no `/approve` line (AD-30 section 5.2). Only a turn that
>   read third-party text, or the delete of an event with guests, asks first, with one Yes/No
>   button. Proposals from the worker, triage, the specialist and schedule repair (and John AI's
>   own background proposals) ask with a Yes/No button that maps to the exact action ID, payload
>   hash and nonce (AD-30 section 12.2); the typed `/approve` line still works.
> - **No consent gate.** The calendar effect skill no longer needs `/skills enable` and an
>   `OwnerConsent`; the calendar tools are core tools whenever the write scope is granted
>   (AD-30 section 11.3). Skills still add no tool.
> - **No closed slot list.** The classifier plus `tool_slots` two-call design, the `CHAT_TOOLS`
>   closed list of five and the "slot phrases must occur verbatim in the message" rule are
>   replaced by one tool-calling chat agent whose tools take typed arguments that code validates
>   (AD-30 sections 2 and 3). The model is guided by templates, not by cue words or phrase lists.
> - **Model edits.** The model may write owner notes, profile lines and text-only chat skills
>   within caps and with history (AD-30 section 5.1), which replaces "no profile edits" above.
>
> What stays: the `event_key` idempotence, the read-back receipt, `sendUpdates=none`, no
> attendees, `unknown` never retried, and the narrow `calendar.events.owned` scope.

- **Status:** partly superseded by AD-30; sections 3-5 adopted (shipped in D4.15).
- **Owner request:** Rodrigo, 28 October 2026: "add it" (create a calendar event from chat),
  "Fix all limits", "The model should be able to create an event or interact with other tools
  from the chat".
- **Implements:** D4.15 (decision-sourced entry in `docs/delivery/traceability.toml`). Builds on
  AD-9 to AD-11 (effects gateway), D4.12 (natural-language actions) and D6.7 (run prepares and
  proposes).
- **Amends:** the capability registry (a third capability), policy revision 1 to 2, and the
  Google consent (one more scope).

## Why

Three findings made "add a meeting from chat" impossible, whatever the model said:

- The registry held only `notify_owner` and `calendar_move_event`, so D4.12 answered an
  add-a-meeting request with "I can't do that from chat yet".
- No live effect adapter was wired. `RunParts.effect_adapters` defaults to `{}` and nothing in
  `src/pa/app.py` sets it, so even an approved calendar move never dispatched in a live `pa run`.
  The only calendar writer was the in-memory `FakeCalendar`.
- The consent asked for `calendar.readonly` only and `calendar_http.py` is read-only.

## Decision

### 1. The model picks which tool; code resolves every value

Chat tools are a closed list, each declared `read` or `effect`. The model chooses one tool from
that list and fills **text slots** (for a create: a title, a `when` phrase and an optional
duration phrase). It never supplies an event ID, a calendar ID, a connection, an attendee, a
recipient or a URL. Code resolves each value:

- time: the D4.10 resolver, against the owner message's own timestamp and zone; a wall time that
  happens twice (25 October 2026, 02:00 to 02:59 in Brussels) is asked about, never guessed;
- calendar and connection: trusted configuration (the consented primary calendar);
- event ID: derived from the effect's identity (owner, calendar, intent), see section 3;
- title: cleaned to one printable line and clipped to 120 characters.

Only the owner's own message, from the paired private chat and identified by the transport,
reaches the classifier. Event titles, mail, source text and retrieved text never do, so an event
that says "add a meeting" or "approve" triggers nothing.

### 2. Read tools run; effect tools propose

Read tools (`agenda`, `tasks`) answer from the owner's data for the owner and create no action.
`flight_search` is a read tool that only prepares: it records an owner-authored travel task that
the existing D6.7 preparation picks up (typed offers, nothing booked). Every effect tool becomes
an `ActionProposal` with a code-rendered preview, and only the exact one-use
`/approve <action> <hash> <nonce>` line dispatches it. "yes", "ok do it" and "sim" never approve.

### 3. The capability `calendar_create_event`

- Policy spec: `PROVIDER_WRITE`, `OWNER_APPROVAL`, the ten-minute approval lifetime,
  `retry_known_not_sent = False`, verifier `calendar.readback_created`, target connection
  required, arguments exactly `calendar_id`, `event_key`, `title`, `start`, `end`.
- `event_key` is the provider event ID: base32hex lowercase (`[a-v0-9]`, 52 characters), derived
  by `event_key_for(owner, calendar, intent_key)` from a hash in which every part is
  length-prefixed, so no value can shift a boundary and collide with another. Google accepts a client-supplied `id`, so a
  second insert of the same ID is HTTP 409, never a second event. A create is therefore
  idempotent across a lost answer, a replay and a crash.
- The payload is built, checked and re-read in one module (`src/pa/actions/calendar_events.py`)
  that the preview, both adapters and the receipt check all use: the owner consents to exactly
  what is sent. Times are canonical UTC to the minute; a duration is 5 minutes to 12 hours; dates
  outside 1970 to 2200 are refused before any arithmetic. A title is one printable line of at
  most 120 characters: bidi controls and every other format character are removed, but the
  zero-width joiner and non-joiner stay, so emoji sequences and some scripts keep their shape.
- Receipt: `calendar.readback_created` reads the event by ID and passes only when title, start
  and end equal what was approved. A conflicting event, a missing one or an adapter that cannot
  report the title is `verifier_failed`. A create receipt never closes an obligation.
- Policy revision 1 to 2. Consent is never carried across a policy change (plan 24.8), so any
  action still pending under revision 1 expires on upgrade.

### 4. The live writer

`src/pa/connectors/calendar_write.py` is the only code that changes a calendar, behind the same
adapter protocol as `FakeCalendar` (`execute`, `lookup`, `readback`) for both capabilities:

| Capability | Request | Body | Preconditions |
|---|---|---|---|
| move | `PATCH /calendars/{id}/events/{event}?sendUpdates=none` | `start`, `end` only | `If-Match: <etag>`; 412 is `known_not_sent` with the stale marker |
| create | `POST /calendars/{id}/events?sendUpdates=none` | `id`, `summary`, `start`, `end` only | 409 is read back and confirmed only if title and times match |

Outcomes follow plan 24.2: a 4xx, or a failure before a connection existed, is `known_not_sent`;
a timeout, a reset or a 5xx after the request left is unknown (`unknown_after_dispatch`), is
never repeated, and is resolved only by `lookup`, which reads the event by ID and reports what
the provider holds. There are no retries anywhere (no transport retries, no loops). Host is
`www.googleapis.com` through the shared allow-list; redirects are not followed; no response body
reaches an exception, a message or a log. The adapter is synchronous because the outbox calls it
from a worker thread; its token source repeats the refresh of `GoogleTokenSource` and, before
every token, checks the stored grant and compares the stored account (the verified principal)
with the one the writer was configured for. A switch of account refuses the write
(`known_not_sent`, nothing sent) and shows in `GoogleCalendarWriter.health()`. The writer also
refuses any HTTP client that follows redirects, reads proxy variables or lacks the host guard
(only `build_google_sync_client` clients pass).

Two path rules protect the URL. An event ID reaches a URL only if it matches
`[A-Za-z0-9_-]{1,1024}`: `.` and `..` are path segments that an HTTP client resolves, which would
turn a request for one event into one for the calendar. And `lookup` confirms a move only when
the event is at the approved times with an ETag that differs from the one the move was planned
against; an event that already sat at the target times (moved by hand, or never changed) is no
evidence, and the action stays unknown.

### 5. The consent

`https://www.googleapis.com/auth/calendar.events.owned` is requested **in addition to**
`gmail.readonly` and `calendar.readonly`. The read path is unchanged. The grant check (H-7)
requires both read scopes and allows one calendar write scope on top; anything else (a mail
write scope above all) is still refused. A grant without a write scope is valid, because Google
lets the owner untick a scope, and it means calendar changes are off: no writer is built,
nothing is proposed, and the reply tells the owner to run `pa google consent`.

**Why the narrow scope.** Checked on 28 October 2026 against the Calendar API documentation
(Context7 copy of developers.google.com/workspace/calendar/api): the scope is described as "See,
create, change, and delete events on Google calendars you own", and the reference pages for
`events.insert` and `events.patch` (also `events.delete` and `events.list`) list
`calendar.events.owned` among the scopes that authorise them. The primary calendar is a calendar
the owner owns. The broader `calendar.events` ("view and edit events on all your calendars", which
includes calendars shared with the owner) is therefore not needed and is not requested. The
reference page for `events.get`, which the receipt check uses, was not among the excerpts
retrieved. It is covered anyway by `calendar.readonly`, which the same grant holds and which the
documentation lists for the read methods. A grant that already holds `calendar.events` (an earlier
consent) is accepted as a fallback, so nobody is made to consent again; both count as "calendar
changes are on". Not verified against a live account: no live Google call is made in this slice.

### 6. Chat tools are skill-driven (owner decision, 28 October 2026)

Rodrigo's instruction: "For the calendar, and other mcps, connections etc. Just create skills for
the agent to use them, for example an event creation skill." So the unit the owner sees and
switches is a **skill**, and a tool is what a skill is tied to:

- **Tools in code, skills as data.** `CHAT_TOOLS` (`agents/chat_slots.py`) is the closed list of
  five tools, each `read` or `effect`. Each has one built-in `SKILL.md`
  (`src/pa/skills/builtin/<name>/`) that teaches the model when the tool applies and how to fill
  its text slots, in English and Portuguese. The skill is tied to its tool **by name, in code**:
  a file with another name or family is refused when it is read, and a skill never adds a tool, a
  slot, a capability, a calendar or a permission (AD-9, AD-12, AD-18, AD-21, H-3). The model never
  sees a tool as something it can call.
- **Selection and slots, two calls.** The D4.12 intent classifier's single first call also sees
  the owner's *active* skills (one `name: summary` line each, inside a fenced data block) and may
  answer `tool_request` with one skill name; a name not offered for this message changes nothing.
  The second call (role `tool_slots`) gets that skill's procedure and the owner's message and
  returns only the slots as typed JSON. A task command stays one call; a tool request is two. The
  classifier and the selector therefore share the first call rather than adding a third.
- **Code owns every value.** The slot phrases must occur verbatim in the owner's message; time is
  `resolve_time` anchored at the message's own timestamp; the calendar (`primary`), connection,
  event, ETag and event ID come from trusted state. An effect tool becomes an awaiting-approval
  `ActionProposal` and nothing else.
- **Activation is the owner's consent.** `/skills enable <name>` (Telegram, `john skills`, the
  session) stores the shipped version, validates it with no model, and activates it through the
  skill registry. The registry accepts an effect-bearing activation (`required_capabilities`
  names the tool's capability) only with a typed, sealed `OwnerConsent` (it names the owner and
  the skill; `issue_owner_consent` is called from `ChatSkills.enable` alone, which the
  router-handled `/skills enable`, the CLI verb and onboarding all reach) from an owner channel
  (the owner chat, the CLI, fixture mode); the worker, the learning path and an imported blueprint
  never get one. Imported skills stay unactivatable. `/skills` never writes the learning policy:
  a second argument to `activate`, `shipped_content_hash`, lets a consented activation of exactly
  the packaged skill skip the `development`-mode requirement (a paused or frozen policy still
  refuses it). Everything that can fail is checked before the first write, and a different skill
  stored under a shipped name and version is reported in plain words.
- **The offer is pinned by content.** A stored version is offered only if its name, version and
  content hash equal the shipped file's, and the cue words of a skill count only then; name, family
  and capability alone are not enough, because a learned or imported version can borrow them.
  For an effect tool the classifier's choice is accepted only if the message holds a cue word of
  that tool, and a slot phrase must be whole words of the message, two characters or more.
- **Replies that quote third parties keep no title.** An agenda reply cites `event:<id>` for each
  line shown and a task list cites `obligation:<id>` for each task, so erasing a source scrubs the
  stored reply; the stored text also holds times and counts only.
- **Approval requests from chat are real approval requests.** The footer sits above the request,
  the text ends with the three lines the Telegram adapter marks, and the reply travels under the
  `approval_request` template (`NlReply.template` through `PlainOutcome`, the supervisor's
  delivery and its retry), so the approve command is tap-to-copy and the stored notice is redacted
  once settled. The intent key of a chat create or move includes the control connection, so a
  message ID that repeats after a re-pair is a new message.
- **Offered but blocked.** A calendar skill can be on while calendar writes are not allowed
  (no write scope, account changed, no connection). The request then gets one reply (naming `john
  google consent`, or saying no calendar is connected) before any slot call, and nothing is queued.
- **Shipped format.** The strict reader has no "no preconditions" form, so every shipped skill
  carries `preconditions: tentative=true,false`, which every message satisfies. Validation (suite
  `builtin-chat`) is text checks only: plain prose, the name is a tool, every slot is named, the
  manifest's capability equals the tool's, the body fits the prompt.
- **Adding a tool** is a reviewed code change plus a skill file; the recipe is in
  `docs/operations.md` ("Adding a tool and its skill").
- **Honest limit: `flight-search`.** D6.7 preparation builds its handoff from a linked source
  window and a triage job, which an owner-authored task does not have, so the tool only records the
  task and the reply says nothing was searched, booked or paid.

## What stays forbidden

- No payment, generic send, generic HTTP, browser-eval or shell capability. No model-chosen URL,
  recipient, calendar, attendee or event ID.
- No attendees, conference data, reminder overrides, description or location on a created event;
  `sendUpdates=none` always, so nobody is emailed.
- No hidden retries in the model, framework, MCP or HTTP write paths; `unknown` never retries
  automatically.
- No model-facing capability that creates jobs or schedules, edits policy or profile, or
  activates skills (H-3). A skill still cannot add a tool or declare a capability.
- No approval by prose. A third party writing "approved", or an event saying so, is source
  content.

## Consequences and open points

- **Schema.** Migration 011 limited `actions.capability` and `action_receipts.capability` to
  `notify_owner` and `calendar_move_event`. Migration 027 rebuilds both tables with the third
  capability and nothing else changed: rows keep their values and `rowid` positions, the seven
  child tables get their rows back (they are emptied and refilled, not dropped), and every
  trigger and index is recreated as it was (`tests/integration/test_migration_027.py`).
- **Wiring** (phase 2): `pa.app._runtime_parts` registers one `LiveCalendarAdapter`
  (`calendar_write.py`) for both calendar capabilities in personal mode. It builds the writer
  lazily on each call from the owner's state: a stored grant with a write scope, exactly one active
  calendar connection, the keyring account equal to that connection's verified principal
  (`principal=`), `calendar_id` `primary` (the id the calendar sync uses). Missing any of them it
  sends nothing. Fixture mode has no live writer and no chat tools. The chat tools reach the owner
  through `plain_action`, so Telegram and the John AI session behave alike
  (`tests/integration/test_chat_parity.py`); `/skills` is in the router, the local channel and
  `john skills`.
- **Health.** `GoogleCalendarWriter.health()` shows as one standing status line while changes are
  off for a connected calendar, and `john doctor` has a "calendar changes" check.
- **Reconciliation after a restart** needs the stored payload of an action by ID. The writer
  takes a `payload_of(action_id)` seam; the adapter passes one that reads the action store with the
  owner ID of the runtime (never the correlation string), so another owner's action ID finds
  nothing (`tests/integration/test_calendar_live_adapter.py`).
- **A corrected request is a new message.** The create's intent key is the owner message identity,
  so redelivery of the same message prepares nothing new, and an edited or repeated request
  needs a new message. The reply that carries the preview says so ("To change anything, send a new
  message").
- **Model accuracy is unmeasured.** The classifier and slot filler ran against a scripted model
  only. The prompt versions are `intent-v2` and `tool-slots-v1`; the laptop accuracy run is still
  to do.
- **Evaluation** has no scenario that creates an event, so the runner has no adapter for the new
  capability; a create row would never be dispatched there and the allowed-effect check would
  flag it.

## Code and tests

- Phase 2 code: `src/pa/agents/chat_slots.py`, `src/pa/agents/tool_slots.py`,
  `src/pa/agents/intent.py`, `src/pa/agents/roles.py`, `src/pa/skills/chat.py`,
  `src/pa/skills/builtin/*/SKILL.md`, `src/pa/skills/registry.py` (`OwnerConsent`),
  `src/pa/channel/chat_tools.py`, `src/pa/channel/plain_action.py`,
  `src/pa/channel/nl_actions.py`, `src/pa/channel/owner_router.py`,
  `src/pa/channel/inbound.py`, `src/pa/cli/*` (the `skills` verb), `src/pa/ops/runtime.py`
  (`ChatWiring`, `calendar_health`), `src/pa/ops/doctor.py`, `src/pa/ops/onboard.py` (section
  `skills`), `src/pa/app.py`.
- Phase 2 tests: `tests/integration/test_chat_tools.py`, `test_chat_skills.py`,
  `test_chat_runtime.py`, `test_chat_parity.py`, `test_calendar_live_adapter.py`,
  `test_calendar_health.py`, `test_onboard_skills.py`, `test_command_parity.py`,
  `tests/unit/test_chat_slots.py`, `tests/unit/test_owner_router.py`,
  `tests/unit/test_role_cards.py`.
- Phase 1 code: `src/pa/core/models.py` (one enum member),
  `src/pa/db/migrations/027_calendar_create_capability.sql`, `src/pa/actions/policy.py`,
  `src/pa/actions/calendar_events.py`, `src/pa/actions/adapters.py` (create on `FakeCalendar`,
  `provider_content_hash`), `src/pa/actions/receipts.py`, `src/pa/channel/previews.py`,
  `src/pa/connectors/calendar_write.py`, `src/pa/connectors/google_auth.py` (scope list).
- Tests: `tests/unit/test_calendar_events.py`, `tests/unit/test_calendar_create_receipt.py`,
  `tests/unit/test_effect_adapters.py`, `tests/unit/test_previews.py`,
  `tests/unit/test_action_policy.py`, `tests/unit/test_google_auth.py`,
  `tests/contract/test_calendar_write.py`, `tests/integration/test_calendar_create_gateway.py`,
  `tests/integration/test_migration_027.py`.

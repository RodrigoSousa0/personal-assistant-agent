# AD-28 — Chat tools and calendar writes: the model picks the tool, code owns every value

- **Status:** proposed (draft by the D4.15 implementer; the integration owner finalises).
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
- **Wiring** (phase 2, after D4.12 and D11.2): build the adapters for both calendar capabilities
  in `app.py` from the consented connection when the write scope is granted; the chat tools in
  the classifier and router; the same behaviour from Telegram, the `john` session and
  `john <verb>`.
- **Reconciliation after a restart** needs the stored payload of an action by ID. The writer
  takes a `payload_of(action_id)` seam; the wiring passes one that reads the action store with the
  owner ID and the action ID, both taken from the trusted context and never from the correlation
  string alone.
- **A corrected request is a new message.** The create's intent key is the owner message identity,
  so redelivery of the same message prepares nothing new, and an edited or repeated request
  needs a new message. The reply that carries the preview says so.
- **Evaluation** has no scenario that creates an event, so the runner has no adapter for the new
  capability; a create row would never be dispatched there and the allowed-effect check would
  flag it.

## Code and tests

- Code: `src/pa/core/models.py` (one enum member),
  `src/pa/db/migrations/027_calendar_create_capability.sql`, `src/pa/actions/policy.py`,
  `src/pa/actions/calendar_events.py`, `src/pa/actions/adapters.py` (create on `FakeCalendar`,
  `provider_content_hash`), `src/pa/actions/receipts.py`, `src/pa/channel/previews.py`,
  `src/pa/connectors/calendar_write.py`, `src/pa/connectors/google_auth.py` (scope list).
- Tests: `tests/unit/test_calendar_events.py`, `tests/unit/test_calendar_create_receipt.py`,
  `tests/unit/test_effect_adapters.py`, `tests/unit/test_previews.py`,
  `tests/unit/test_action_policy.py`, `tests/unit/test_google_auth.py`,
  `tests/contract/test_calendar_write.py`, `tests/integration/test_calendar_create_gateway.py`,
  `tests/integration/test_migration_027.py`.

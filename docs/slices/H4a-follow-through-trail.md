# Slice H4a — the follow-through trail

## Brief

| Field | Value |
|---|---|
| Package / tasks | [AD-38](../decisions/AD-38-one-harness-three-interfaces.md) section 2 (the follow-through trail is what separates John from Hermes), section 3 row H4a, rule R6 (one set of view models). Builds on [AD-37](../decisions/AD-37-tasks-v2-and-visible-agents.md) steps and planner runs ([TV2-a](TV2-a-task-edits-and-steps.md), [TV2-b](TV2-b-planner-and-routing.md)), DR1a-2 (`LinkAuthor`, `obligations.origin`), D6 (actions, approvals, outbox, receipts), D3.21/AD-31 (dropped text). Hermes comparison ([hermes-comparison-2026-11-18.md](../delivery/archive/hermes-comparison-2026-11-18.md)) section 3.9, row "What neither shows": an obligation board with evidence provenance and an effects ledger per action |
| Human owner / reviewer | Rodrigo; three-layer review (blind, edge, acceptance) plus a security review (erasure, secrets on shared screens, owner scoping). AD-38 does not require the security review for H4a; the lessons ("a security review is worth its cost on every slice") do |
| Base commit | Briefed on `b1156a2` (`integration/teacher-improvements`, H0 merged). TV2-a's lines are quoted from `0d2ef1c` (`slice/tv2a-task-edits-and-steps`, in review). The effective base is the integrated tip after TV2-a merges; the orchestrator records it here |
| Branch | `slice/h4a-follow-through-trail` |
| Mode | fixture only. Synthetic data in temporary databases; no model call, no live account, no GPU |

**Start condition.** H4a starts after TV2-a is merged into `integration/teacher-improvements`,
review fixes included (AD-38 section 3: "H4a after TV2-a"). Every file H4a edits is also edited by
TV2-a (`channel/commands.py`, `channel/owner_text.py`, `cli/views.py`, `cli/screens.py`,
`cli/session.py`), and the trail reads what TV2-a adds: the reminder key prefixes, the owner-edit
reasons and the step service. H0 is already merged at `b1156a2`, so `OwnerInterface` and
`interface_of` are available. Line numbers below are from `b1156a2` unless marked `0d2ef1c`; they
will move, and the implementer re-verifies each one before relying on it.

**Overlap with the other AD-38 slices (checked against section 3's allowed paths):**

- H1a (`ops/runtime.py` ask section, `memory/conversation.py`, `agents/chat_context.py`,
  `appserver/api.py` chat routes): no shared file. H4a only reads `interface_of`. They may run in
  parallel.
- H1b (`channel/edit_confirm.py`, `channel/tap_handler.py`, `web/`, `appserver/`,
  `actions/approvals.py`): no shared file. The Why button (`tap_handler.py:414-440`) builds a `/why`
  command and sends the handler's reply, so it gets the trail with no edit. If H1b stores the app
  confirmation code in a new table, the trail does not read it (follow-up).
- H1c (`tests/integration/test_command_parity.py`, `appserver/`): H4a does not edit the parity
  file; its own parity test is a new file.
- H2a, H2b, H3 (`cli/lazy_ask.py`, `cli/ask.py`, `appserver/auth.py`, `ops/runtime.py`,
  `agents/chat.py`): no shared file.
- H5a (`db/retention.py`, `ops/memory_view.py`): no shared file. H4a calls `dropped_text_notes`
  only.
- H5b (`memory/notes.py`, `agents/chat_tools.py`): no shared file.
- H4b (`app/`, Andrei): the consumer of `trail_to_json`, through a route the orchestrator adds
  after H4a (decision D7).

**Traceability.** The `H4a` entry already exists (`docs/delivery/traceability.toml:1252-1255`,
added with H0). The slice edits only that entry.

**How to read [decision].** Each owner choice is marked **[decision]** with a recommendation. The
slice implements the recommendation unless the integration owner records another choice in this
brief before the slice starts.

**Why (verified on `b1156a2`):**

- **What `/why` shows today.** Telegram (`channel/commands.py:786-841`): the state, up to five
  evidence moments with "text no longer kept" notes, the next step, pending actions and the handle.
  TV2-a adds a `Steps · 2/4` line (`0d2ef1c` `commands.py:1137-1190`). The terminal (`cli/screens.py:469`
  `draw_why`, from `WhyView` at `cli/views.py:219-259`) shows the same as counts. Neither shows
  links, revisions, runs, steps, reminders, notices, decisions, dispatch attempts, receipts or how
  the task closed.
- **The app already joins part of it, with two gaps.** `task_detail` (`appserver/views.py:413-440`)
  adds history, reminders, the preparation and actions. Its `_evidence` (`:320-370`) leaves out a
  citation that `validate_evidence` refuses ("an unreadable citation is left out, never guessed"),
  so an erased message silently disappears instead of being shown as erased. Its `_actions`
  (`:389-410`) selects no payload, preview or nonce (good) but has no decisions, attempts or
  receipts.
- **A completed preparation run is tied to its task only by its episode.** `_record_run` writes
  `failure_stage = None` for a completed run (`ops/prepare.py:358`), and the run has no job or
  window. Failed, stale and research attempts carry `prepare:<obl>:<rev>`,
  `prepare-retry:<obl>:<rev>:<n>` or `research-retry:<obl>:<rev>:<n>` (`:338-343`). Every attempt
  runs in the episode keyed by its request key (`episode_id_for_key`, `db/runs.py:28`; key
  `prep-<obl>-r<rev>-a<n>`, `agents/handoff.py:90-98`), and a specialist claim stores that key
  (`specialist_runs`, `008_specialist_runs.sql:2-14`). A planner run carries
  `plan:<obl>:<rev>` for every outcome (`agents/planner.py:86`, `:332`). A triage run carries its
  window (`003_obligations_runs.sql:138-170`), and the window's link names the obligation.
- **No existing run reader fits.** `RunRepository.list_runs` (`db/runs.py:206`) parses every
  `output_json` as a `TriageExtraction` (`:197`), so it fails on other runs. The API contract's
  agents route says it reads `EpisodeRepository.list_runs`, which does not exist
  (`docs/slices/APP-api-v1.md:161-174`). That route maps roles from the role cards' prompt
  versions (`ops/runtime.py:1486`), so `prepare-v1` and `plan-v1` runs get `role: null`, and it
  takes `task_id` from a join on `jobs` (`appserver/views.py:513`), so preparation and planner
  runs get `task_id: null`.
- **The link author is not stored.** Triage computes `LinkAuthor` (`ingest/triage.py:303`), but
  `obligation_links` keeps only intent, outcome, obligation, revision and time
  (`003_obligations_runs.sql:60-75`; `insert_link`, `db/obligations.py:367`). It cannot be
  recomputed exactly: an unchanged link writes no event, and an event stores only the evidence the
  link added.
- **The channel of a decision is a trusted channel, not an interface.** `approval_decisions.channel`
  is `cli`, `fixture`, `owner_chat` or `worker` (`011_actions_gateway.sql:61-72`), as is
  `confirmation_tokens.channel` (`029_owner_chat_writes_notes.sql:270-285`). The app and the
  terminal both act as `cli` (AD-38, H0 clarification 3), so a stored decision says "terminal or
  app", never which. Automatic and direct actions write no decision row
  (`actions/proposals.py:465`). A reissue is CLI-only (`020_action_target_connection.sql:65-75`).
- **Erasure has four shapes the trail must not undo.**
  - An erased event's body row survives when another retained event shares its content hash
    (`erase_event_body`, `db/retention.py:87-89`), so a reader that fetches a body by hash would
    show erased words.
  - A retracted message keeps its text, which is never reused (`ingest/triage.py:130`).
  - An erased action has `payload_json` and `preview` NULL and `redacted = 1` (CHECKs in
    `029_owner_chat_writes_notes.sql:62-122`).
  - A reply that cited erased content becomes `[erased]` with `cited_json = '[]'`
    (`025_conversation_turns.sql:84`, and `:119` when the obligation itself is redacted), so the
    link from the reply to the task is gone.
- **Telegram has a reply cap and a minimal mode.** Command replies are clipped at
  `MAX_REPLY_CHARS = 1500` (`channel/inbound.py:118`, `clip_reply` at `:720`). Minimal mode reduces
  a `/why` reply by dropping only the lines that start with `NEXT_STEP_MARK`
  (`channel/telegram.py:1592-1620`; the mark at `channel/commands.py:1026`). Existing pins: a
  Telegram `/why` holds no `evt_`, no "revision", no provider message ID, no nonce and no full
  payload hash (`tests/integration/test_owner_commands.py:443-472`), and the terminal's why screen
  holds no "revision" (`tests/integration/test_command_parity.py:427-440`).
- **Times.** `StyledBuilder.moment` (`channel/owner_text.py:268-273`), `when_plain` (`:712`) and
  `fmt_when` (`cli/render.py:280`) show Brussels time and add the zone abbreviation only in the
  hour that happens twice. A source's own zone is `TemporalAnchor.zone` (`core/models.py:359`).

**Goal (one sentence):** one typed, read-only view model per obligation joins, in the order John
recorded them, everything John knows about how the task came to be and what happened to it, from
the quoted message to the receipt or the owner's word that closed it, naming the roles that keep no
record instead of inventing them; `/why` renders it in the terminal and in Telegram's short form,
and `trail_to_json` gives the same model to the app's timeline later.

**Allowed paths:**

- `src/pa/obligations/trail.py` (new): the records, `build_trail`, and the closed code tables
  (run label to role, reason to actor, notice template to notice kind, reminder key to reminder
  kind).
- `src/pa/cli/views.py`: `trail_to_json` only, next to `why_to_json`. `WhyView`, `build_why_view`,
  `why_to_json` and `tasks_to_json` stay byte for byte the same (APP-api-v1 line 119 freezes `why`
  as exactly `why_to_json(build_why_view(...))`).
- `src/pa/cli/screens.py`: a new `draw_trail` and its phrase table. `draw_why` unchanged.
- `src/pa/cli/session.py`: `_why` only (`:758`), which draws the trail after the why screen.
- `src/pa/channel/commands.py`: `_why` only (the trail block before the handle) and its new
  constants.
- `src/pa/channel/owner_text.py`: new keys in `LABELS` (`:719`), English and Portuguese, nothing
  else.
- `docs/delivery/traceability.toml`: the `H4a` entry only.
- Tests (all new files): `tests/unit/test_trail_tables.py`, `tests/integration/test_trail.py`,
  `tests/integration/test_trail_erasure.py`, `tests/integration/test_trail_render.py`,
  `tests/policy/test_trail_boundaries.py`. Helpers go in a new `tests/integration/trail_support.py`.

AD-38's row names `obligations/trail.py`, `channel/commands.py` and `cli/views.py`. The terminal
draws in `cli/screens.py` and builds the screen in `cli/session.py`, and Telegram's words live in
`owner_text.py`'s label table, so those three are added.

**Frozen contracts consumed:**

- `pa.core.models`: `Obligation`, `ObligationState`, `EvidenceRef`, `TemporalAnchor`,
  `LinkIntent`, `LinkOutcome`, `LinkAuthor`, `RunStatus`, `ActionState`, `ApprovalMode`,
  `CapabilityId`, `TrustedChannel`, `OwnerInterface`, `StepKind`, `StepState`, `StepOrigin`,
  `ObligationStep`, `ERASED_STEP_LABEL`, `step_progress`, `is_owner_authored`,
  `OWNER_TASK_PREFIX`. `ErrorCategory`, `PaError`.
- Reads: `ObligationService.get_obligation`, `history`, `redactions`
  (`obligations/service.py:1043-1062`); `origin_of` (`db/obligations.py:45`);
  `StepRepository.list_steps` (`db/obligation_steps.py:263`); `validate_evidence`
  (`memory/evidence.py:62`); `dropped_text_notes` (`db/retention.py:401`);
  `store.events.retracted_ids` (`db/repositories.py:749`); `interface_of`
  (`memory/conversation.py:112`); `require_owner_channel` (`memory/evidence.py:38`).
- Keys and labels, used and never re-spelled: `episode_id_for_key` (`db/runs.py:28`),
  `request_key` and `request_key_prefix` (`agents/handoff.py:90-98`), `plan_stage`
  (`agents/planner.py:86`), `PREPARE_PROMPT_VERSION` (`ops/prepare.py:130`),
  `MAX_PREPARE_ATTEMPTS` (`:135`), `PLAN_PROMPT_VERSION` (`agents/planner.py:71`), the triage
  `PROMPT_VERSION` (`ingest/triage_prompt.py:52`), `SNOOZE_KEY_PREFIX`, and TV2-a's
  `REMIND_KEY_PREFIX` and `FOLLOW_UP_KEY_PREFIX` (`0d2ef1c` `obligations/reminders.py:373`,
  `:554-555`), `OWNER_DONE_RECEIPT_PREFIX` (`obligations/service.py:101`),
  `SYSTEM_CLOSE_REASONS` (`:211`), `RETRACTION_REASON` (`ingest/retraction.py:50`). Where an
  import would make a cycle or pull model code into the read path, the trail copies the constant
  and a unit test pins it equal to the owner's (the `agents/roles.py` pattern).
- Renderers: `StyledBuilder`, `label`, `task_handle` (`channel/owner_text.py`), `clean_line`
  (`channel/commands.py:316`), `safe_text`, `short_id`, `fmt_when`, `fmt_clock_time`
  (`cli/render.py`), `voice.source_name` (`cli/voice.py:82`), TV2-a's `step_words`
  (`0d2ef1c` `obligations/steps.py:248`), `_utc_text` (`cli/views.py:262`).
- The schema as it is: no migration (see the orchestrator contract).

**Forbidden in this slice:**

- Core types, migrations, `pa.db`, `uv.lock` and action policy. If a contract change seems needed,
  stop and report.
- Any write, from the builder or the renderers: no touch, no cache, no "last viewed" mark. Reads go
  through `store.db.reader()`.
- Any model call, and giving the trail to a model: no chat tool, pack section, prompt or skill reads
  it (acceptance item 32).
- Selecting secrets or bodies in SQL: `actions.payload_json` (except the one
  `json_extract(payload_json, '$.arguments.template')` for a notice), `actions.preview`,
  `nonce_hash`, `confirmation_tokens.token_hash`, `replaced_nonce_hash`, `claim_token`,
  `provider_reference`, `runs.output_json`, `runs.failure_message`, `preparations.payload_json`,
  `specialist_runs.output_json`, `conversation_turns.text` and `plan_json`. A source body is read
  only through `validate_evidence` for an event the trail has already found retained.
- `LIKE` with an obligation ID (IDs contain `_`, a `LIKE` wildcard). Prefixes are compared with
  `substr(column, 1, ?) = ?`, as `ops/prepare.py` does.
- A regex, keyword or phrase list over the owner's or a source's words. The code tables read only
  code-written values (run labels, reason codes, key prefixes, template codes).
- Changing `why_to_json`, `tasks_to_json`, `WhyView`'s existing fields, `draw_why`, the API routes
  or `docs/slices/APP-api-v1.md`.
- A new command, verb or flag (decision D5), a new route (decision D7).
- Live calls and GPU runs.

**Orchestrator contract (before the slice):** none for the recommended path. Two optional changes,
neither assumed:

1. **Store the link author** (decision D2, alternative): migration 041 adds
   `obligation_links.author TEXT CHECK (author IS NULL OR author IN ('owner', 'mixed', 'others'))`,
   NULL for every row written before it (rendered "not recorded"), and `insert_link` writes
   `command.author`. `LinkResult` and the core records stay as they are. It needs the
   `downgrade_newest` support of the DR1c lesson and its own migration test.
2. **An index `runs (owner_id, episode_id)`**, only if the evidence for item 23 shows the
   preparation-run lookup is slow. The lookups are batched and bounded; no index is expected.

**Design, fixed:**

1. **The builder.** `build_trail(store, ctx, obligation_id, now, *, minimal) -> Trail | None` in
   `pa.obligations.trail`.
   - `require_owner_channel(ctx)` first: a `WORKER` context gets `permission_denied`, so no
     background role reads the trail.
   - The obligation is read with `ObligationService.get_obligation` (owner-scoped). An unknown ID
     and another owner's are both `None`, and `/why` gives the one not-found reply it gives today.
   - Every query has `owner_id = ?`, and every join is on `(owner_id, key)`. Values that name the
     obligation inside text (a `task_ref`, a run stage, a request key, a cited reference) are
     matched exactly and only among this owner's rows.
   - Reads only, inside `store.db.reader()`. No model, network or file I/O.
2. **The records** (frozen dataclasses with `slots=True`). `Trail` holds:
   - `obligation_id`, `state`, `kind`, `origin` (`source` or `owner`, from `origin_of`), `revision`;
   - `titles_hidden` (the minimal-replies setting);
   - `entries: tuple[TrailEntry, ...]`, in time order;
   - `omitted`, the number of entries the builder's cap left out;
   - `complete`, False when any table read hit its cap;
   - `gaps`, the roles that keep no run record (design 5);
   - `not_recorded`, the facts no table keeps (design 5).

   `TrailEntry` is a union of one record per kind. Each record has `at`, an aware UTC instant: when
   John recorded it, which gives the order. Fields are code values, counts, times and the IDs the
   owner can act on (action IDs, step numbers). Outside words appear only in `quote` and `label`.

   | Kind | Read from | Fields | `at` |
   |---|---|---|---|
   | `source` | the obligation's evidence refs, one entry per event; `source_events`; `source_retractions`; the connection's state | `sent` (anchor instant or day, or none), `source_zone`, `provider` (code, rendered by `source_name`), `interface` (`interface_of(resource_id)`, only for an owner-command event), `from_owner_account` (`from_me`), `forwarded`, `event_kind`, `text` (design 3), `quote`, `added_in` (the revision whose event added it) | `observed_at` |
   | `link` | `obligation_links` of this obligation | `intent`, `outcome`, `revision`, `author` (`LinkAuthor` or None: not recorded, D2) | `recorded_at` |
   | `revision` | `ObligationService.history` | `revision`, `from_state`, `to_state`, `reason` (code), `actor` (design 4), `from_message` (window present), `evidence_added` (count) | `recorded_at` |
   | `redaction` | `ObligationService.redactions` | `revision`, cause `source_erased` | `recorded_at` |
   | `run` | `runs` and `episodes` (design 6) | `role` (or None), `label` (the run label), `model_id`, `status`, `failure` (category or None), `model_calls`, `seconds` (`ended_at - started_at`), `revision`, `attempt`, `budget` (episode calls used and cap, active seconds used and cap) | `started_at` |
   | `preparation` | `preparations` | `revision`, `state` (`ready` or `invalidated`) | `created_at` |
   | `step` | `StepRepository.list_steps` | `ordinal`, `kind`, `origin`, `state`, `label` (custom only), `label_erased`, `added_in` (`obligation_revision`), `changed_at` (`updated_at` when after `created_at`) | `created_at` |
   | `reminder` | `jobs` of kind `obligation_reminder` | `reminder` (`derived`, `snooze`, `remind`, `follow_up`, from the key prefixes), `run_at`, `state` (`pending`, `done`, `cancelled`, `held`, as `_REMINDER_STATES` maps them), `revision` | `created_at` |
   | `action` | `actions` with `obligation_id = ?` or `task_ref = ?` | `action_id`, `capability`, `notice` (template code for `notify_owner`, mapped through a closed table; None when redacted or unknown), `origin`, `approval_mode`, `state`, `payload_hash` (abbreviated, design 8), `revision` (pinned), `redacted`, `cancel_reason`, `expires_at` | `created_at` |
   | `decision` | `approval_decisions`, `confirmation_tokens`, `approval_reissues`; derived for `automatic` and `direct` | `action_id`, `how` (`approved`, `denied`, `confirmed`, `declined`, `expired`, `superseded`, `reissued`, `automatic`, `direct`), `channel` (`TrustedChannel` or None), `for_this_payload` (decision hash equals the action's) | `received_at`, `consumed_at` or `issued_at`, `reissued_at`; the action's `created_at` for derived ones |
   | `dispatch` | `dispatch_attempts` | `action_id`, `attempt`, `outcome` (`confirmed`, `known_not_sent`, `unknown`, or None while in flight), `failure`, `finished_at` | `claimed_at` |
   | `receipt` | `action_receipts` | `action_id`, `capability`, `phase`, `origin`, `verifier` | `observed_at` |
   | `closure` | the obligation's `receipt_id` and latest event | `how` (design 4), `action_id` (for a receipt closure) | the closing event's `recorded_at` |
   | `chat_reply` | `conversation_turns` (D3) | `interface` of the question it answered | `created_at` |

3. **Text state of a source** (`text`), decided in this order, from stored facts only:
   - `erased`: `retention = 'erased'`. No body is read, even when a body row with the same content
     hash exists for another event.
   - `retracted`: the event is in `source_retractions` (shown as "deleted by the sender").
   - `source_removed`: the connection is revoked or forgotten (`validate_evidence` refuses it).
   - `dropped`: retained with no body row (AD-31, `dropped_text_notes`).
   - `unquotable`: `validate_evidence` or `EvidenceRef.quote` refused the span.
   - `kept`: otherwise. Then `quote` is the span through `clean_line(…, 200)`, and None under
     minimal replies.

   Only `kept` ever has a quote. The quote is read through `validate_evidence(conn, ctx, ref,
   publishing=False)` and the event's own body, never by content hash alone.
4. **Actors and closure, from code values.**
   - `actor` of a revision: `owner` when the reason starts with `owner_` (the rule `_owner_engaged`
     already uses); `sweep` for `SYSTEM_CLOSE_REASONS`; `receipt` for `receipt_verified`;
     `source` when the event has a window or the reason is `RETRACTION_REASON`; `unknown`
     otherwise. Never guessed from anything else.
   - `closure.how` for a closed task: `receipt` when `receipt_id` is one of this owner's
     `action_receipts` (the entry names the action); `owner` when it starts with
     `OWNER_DONE_RECEIPT_PREFIX` (the key after the prefix is never shown); `unreadable`
     otherwise.
   - For a cancelled task: `owner` for `owner_dismissed`, `sweep` for `SYSTEM_CLOSE_REASONS`,
     `source` for a `cancelled` event that came from a window. A contact's cancel is never shown as
     the owner's.
5. **Gaps, named and never filled.**
   - `gaps` is always the four roles AD-38 names: `chat`, `owner_facts`, `skill_learner` and
     `briefer` (`RoleName` values), each with the fixed reason `no_run_record`. They are present on
     every trail, whether or not the role touched the task, because nothing records whether it did.
   - `not_recorded` lists `link_author` (unless D2's migration lands), `step_history` (a step keeps
     only its latest state, AD-37 1.3) and `edit_interface` (an owner edit's event does not say
     which interface it came from).
   - No run entry ever has one of the four roles. A briefing notice about the task appears as an
     `action` entry, never as a briefer run.
6. **Which runs belong to the task.**
   - **Triage**: runs whose `window_id` is one of this obligation's linked windows and whose label
     is the triage family (`triage-` code-label prefix). A digest run of the same window is not
     shown: it is about the chat, not the task.
   - **Preparation** (role `specialist`): runs with label `PREPARE_PROMPT_VERSION` in an attempt
     episode of any revision. The episodes are found two ways, unioned:
     - `specialist_runs` rows whose `request_key` starts with `request_key_prefix` of that revision;
     - `episode_id_for_key(request_key(revision, n))` for attempts 1 to `MAX_PREPARE_ATTEMPTS + 1`.

     Plus runs whose stage is exactly `prepare:<obl>:<rev>` or starts with
     `prepare-retry:<obl>:<rev>:` or `research-retry:<obl>:<rev>:`. Revision and attempt come from
     the key or stage by splitting on its separators. Episode IDs go into `IN` lists in batches of
     at most 500, as `dropped_text_notes` does.
   - **Planner**: runs with label `PLAN_PROMPT_VERSION` and stage exactly `plan_stage(obl, rev)`.
   - **Role table**: `RUN_LABEL_ROLES` maps `PREPARE_PROMPT_VERSION` to `specialist` and
     `PLAN_PROMPT_VERSION` to `planner`; the triage family maps to `triage`. Any other label has
     `role = None` and is rendered "a model run" with its label. No role is guessed.
   - Only these columns are read: `run_id` (internal, never rendered), `status`, `prompt_version`,
     `model_id`, `model_calls`, `started_at`, `ended_at`, `failure_category`, `failure_stage`,
     `episode_id`; and the episode's `calls_used`, `max_calls`, `active_ms_used`,
     `max_active_ms`.
7. **Order and caps.**
   - Sort key: `at`, then a fixed kind rank (`source`, `link`, `revision`, `redaction`, `run`,
     `preparation`, `step`, `reminder`, `action`, `decision`, `dispatch`, `receipt`, `closure`,
     `chat_reply`), then a stable ID. Building twice gives equal records.
   - Read cap: at most `MAX_TRAIL_READ = 500` rows per table, newest first; the first revision and
     the first evidence ref are always read. A table that had more sets `complete = False`.
   - View-model cap: at most `MAX_TRAIL_ENTRIES = 400` entries, the first `TRAIL_HEAD = 10` and the
     newest 390, with `omitted` exact. When `complete` is False, every form says "at least N more".
8. **Display rules shared by every form.**
   - Times are aware UTC in the record. Before any `astimezone`, a value outside 1970 to 2200 is
     rendered "time out of range" (the lessons' date rule; a provider timestamp at year 9999 must
     not raise `OverflowError` in `/why`).
   - Brussels display through the existing helpers, with the zone abbreviation only in the
     repeated hour. The terminal adds the sender's own time and zone when `source_zone` is set and
     its offset differs from Brussels at that instant. JSON carries `_utc_text` and the zone key.
   - A payload hash is shown as `sha256:` plus its first 12 hex digits and `…`, never whole.
   - `unknown` is rendered "outcome unknown, not retried", an attempt in flight "sending, no
     outcome recorded", `known_not_sent` "not sent". None of them uses the word for "sent" in
     either language.
   - The `cli` channel is rendered "terminal or app", `owner_chat` "Telegram". An owner-command
     source names its interface through `interface_of`.
9. **Telegram short form** (`_why` in `channel/commands.py`):
   - TV2-a's reply stays as it is, line for line. The trail block goes after the pending actions
     and before the handle, which stays the last line.
   - The block is: a head `Trail · N entries`, a line `… M earlier` when entries are left out, the
     newest entries in time order, one line each (`• <moment> · <code phrase>`), and
     `• Not recorded: chat, owner facts, skill learning, briefing`.
   - **Fits by construction.** The renderer builds the rest of the reply, measures it, then adds
     trail lines newest first while the whole reply stays at most `MAX_REPLY_CHARS`. `M` counts
     everything not shown, so `clip_reply` never has to cut. If no entry fits, the head says how
     many there are and that the terminal shows them.
   - **No outside words** (decision D4): no quote, no custom step label, no title. No event,
     window, job or run ID, no provider message ID, no payload hash, no raw state code
     (`awaiting_approval` is rendered with `_action_word`), and no word "revision". So minimal mode,
     which keeps every line but the next step, stays safe.
   - Words come from new `LABELS` keys in English and Portuguese.

   Example lines (English): `• 2026-10-24 19:06 · created from a WhatsApp message`,
   `• 2026-10-25 02:30 CET · preparation · specialist · 4 calls · 31 s · done`,
   `• 2026-10-26 09:00 · approved in Telegram`, `• 2026-10-26 09:01 · outcome unknown, not retried`,
   `• 2026-10-27 08:00 · closed on a verified calendar read-back`.
10. **Terminal** (`draw_trail(ui, trail, now)` in `cli/screens.py`, called by `session._why` after
    `draw_why`):
    - At most `MAX_TERMINAL_ENTRIES = 40`: the first 5 and the newest 35, with a `… N more` line
      between them.
    - A source's quote is on its own indented line, inside quotation marks, after a muted
      `quoted:`. It goes through `safe_text`, and minimal replies show `hidden` instead.
    - Action IDs through `short_id`, payload hashes abbreviated, run labels shown.
    - Revision numbers, model IDs and episode budgets appear only with `ui.verbose`, as `draw_why`
      shows its revision only then. The default screen never prints the word "revision" (the parity
      pin).
    - The gap and not-recorded lines come last.
    - `john why <task>` runs the session's `/why`, so it shows the trail too. With `--db` or
      `--owner` it prints the channel text, which is the Telegram short form.
11. **JSON** (`trail_to_json(trail)` in `cli/views.py`):
    - Schema 1: `{"schema": 1, "id", "state", "kind", "origin", "revision", "complete", "omitted",
      "entries": [{"kind", "at", ...}], "gaps": [{"role", "reason"}], "not_recorded": [...]}`.
    - Every entry is one object, with the record's fields as codes, numbers, `_utc_text` instants
      and the abbreviated hash.
    - It follows APP-api-v1's rules for every route: `quote` and `label` are already cleaned and
      `null` under minimal replies; never a nonce, an approve line, a token, a full hash or a body.
    - H4a wires it to no route and no verb (decisions D5 and D7).
12. **Budget.** The trail never reaches a model in this slice. Its sizes are bounded by the caps
    above: Telegram at most 1,500 characters (the adapter's 4,096-unit `fit_message` stays the last
    guard), the terminal 40 entries, the JSON 400 entries.

**Decisions:**

- **[decision] D1. Interfaces for decisions.** Recommendation: render the stored channel as it is,
  `cli` as "terminal or app" and `owner_chat` as "Telegram", and add `edit_interface` to
  `not_recorded`. Alternative: record the interface on decisions and obligation events; that is a
  schema change and an H1b concern.
- **[decision] D2. The link author.** Recommendation: H4a shows `author: not recorded` on every
  link, and each source entry shows the stored sender facts (`from_owner_account`, `forwarded`,
  kind). That is enough to tell a contact's cancel from the owner's (item 19). Alternative: the
  orchestrator's migration 041 (contract item 1) before H4a; then the trail shows the triage verdict
  for links written after it.
- **[decision] D3. Chat replies that cite the task.** Recommendation: show each assistant reply
  whose `cited_json` holds `obligation:<id>` as a `chat_reply` entry with its time and its
  question's interface, never its text. A reply blanked by erasure loses its references, so it is
  not shown, and nothing of it comes back (item 12). Alternative: no chat entries; the chat stays a
  bare gap.
- **[decision] D4. Telegram short form.** Recommendation: no outside words at all, and the newest
  entries that fit the 1,500-character reply. Alternative: quotes on lines that start with
  `NEXT_STEP_MARK`, which minimal mode drops; that shares a 1,500-character budget with quotes and
  shows fewer entries.
- **[decision] D5. Seeing every entry before H4b.** Recommendation: no new verb or flag. The
  terminal shows 40 entries, and `trail_to_json` is tested directly. Alternative:
  `john why <task> --json --trail` prints `trail_to_json`; it edits `cli/parser.py` and
  `cli/program.py`.
- **[decision] D6. Caps.** Recommendation: `MAX_TRAIL_READ = 500` per table,
  `MAX_TRAIL_ENTRIES = 400` (first 10 and newest 390), terminal 40 (first 5 and newest 35),
  Telegram filled to its budget. Alternative: a smaller view-model cap (200) if the app's JSON size
  matters.
- **[decision] D7. The app's route.** Recommendation: after H4a merges and before Andrei starts H4b,
  the orchestrator adds `GET /api/v1/tasks/{id}/trail` returning
  `trail_to_json(build_trail(...))` and amends APP-api-v1. Alternative: H4a adds the route; it then
  needs `appserver/` and the contract amendment before the slice starts.

**Acceptance behaviour** (each item maps to a test and names the defect it catches; fixture only):

*The builder and owner scoping*

1. **The flagship trail.** A fixture walks one travel task through:
   - a WhatsApp message, a triage run, `created` (proposed), `/accept`, the template steps;
   - a preparation run (completed, so `failure_stage` NULL), a planner run and its steps, a
     `prepared` notice confirmed;
   - a calendar move proposed in exact mode, approved from Telegram, dispatched `confirmed`, a
     `domain_completed` receipt, closed on the receipt.

   The trail has every kind in time order. The runs have roles `triage`, `specialist` and
   `planner`, calls and seconds from their rows, and the payload hash is abbreviated. *Catches: a
   missing join; the completed preparation lost because it has no stage; `prepare-v1` and `plan-v1`
   with no role (the app's agents route defect).*
2. **Another owner.**
   - `/why` with owner B's obligation ID gives the same reply as an unknown ID, and `build_trail`
     returns None.
   - Owner B's rows that name A's obligation are never in A's trail: a `task_ref`, a run stage
     `plan:<A>:1`, a request key `prep-<A>-r1-a1`, a reply citing `obligation:<A>`.
   - A `WORKER` context gets `permission_denied`.

   *Catches: a cross-owner leak through text keys; a background role reading the trail.*
3. **IDs that share a prefix.** Obligations `obl_ab12` and `obl_ab123`, and revisions 1, 10 and 11:
   no run, stage, step or reminder is attributed to the wrong one. *Catches: `LIKE` with `_` as a
   wildcard; `plan:<obl>:1` matching `plan:<obl>:10`.*
4. **Roles are never guessed.**
   - A digest run on a linked window is not shown.
   - A triage run with an older `triage-` label is `triage`.
   - A run with an unknown label is "a model run", `role = None`.

   *Catches: invented roles.*
5. **Read only.** With a second connection holding `BEGIN IMMEDIATE`, `/why` still builds and
   replies. `PRAGMA data_version` seen by another connection does not change, and building twice
   gives equal records. *Catches: a hidden write in a read path.*

*Erasure, redaction and outside words*

6. **Erased source.**
   - The source entry is `erased` with its time; a `redaction` entry is present.
   - No word of the message appears in the Telegram reply, the terminal screen or the JSON.
   - The custom step label reads as erased, and the typed steps stay.

   *Catches: an erased message dropped silently (as the app's `_evidence` does) or quoted.*
7. **Shared body.** The erased event's content hash is shared with a retained message, so the body
   row still exists. The entry is still `erased` with no quote, while the other message's own
   trail quotes it. *Catches: reading a body by content hash (lessons: erase by identity).*
8. **Retracted, removed, dropped.**
   - A retracted message (body kept) is "deleted by the sender", with no quote.
   - A message on a revoked connection is `source_removed`, with no quote.
   - A message whose text retention dropped is "text no longer kept".

   *Catches: quoting text that is kept but must not be reused.*
9. **Unquotable span.** A span past the end of its body is `unquotable`, and `/why` does not fail.
   *Catches: an exception from `EvidenceRef.quote` reaching the owner.*
10. **Redacted actions.** A notice and a proposal whose payload was erased show "content erased",
    keep their state (an `unknown` stays `unknown`) and name no notice kind. No preview appears
    anywhere. *Catches: a redacted action shown as a live one, or its preview read.*
11. **Third-party text is data.**
    - A quote holding an ANSI escape, `‮`, line breaks, `<|im_start|>` and a line shaped like
      `/approve act_x sha256:… 123456` is one line in the terminal, controls stripped, inside
      quotation marks.
    - It is absent from Telegram, and `null` in the JSON under minimal replies.
    - The terminal says `hidden` under minimal replies.

    *Catches: terminal escape injection; outside words on a shared screen.*
12. **Blanked reply (D3).** Reply R cites `obligation:<id>` and `event:E`; it appears as a
    `chat_reply`. After E is erased, R is `[erased]` with no references: it is no longer listed,
    and no text of R appears in any form. *Catches: resurrecting a blanked reply, or re-linking it
    by time.*

*The effects ledger*

13. **Unknown is never sent.**
    - An action `unknown` with an attempt `unknown` reads "outcome unknown, not retried" in all
      three forms. Its line holds no form of "sent" (English or Portuguese), and the task stays
      open.
    - An attempt with no outcome ("sending, no outcome recorded") and `known_not_sent` ("not sent")
      are distinct.

    *Catches: an overclaimed effect (AGENTS.md: `unknown` never retries automatically).*
14. **Decisions and interfaces.**
    - An exact approve from `owner_chat` reads "Telegram". One from `cli` reads "terminal or app",
      never "terminal" alone.
    - A deny; confirm tokens `approved`, `declined`, `expired` and `superseded`; a reissue (no hash
      shown).
    - An automatic notice reads "no approval needed". A direct chat write reads "asked in your chat
      turn". Neither has an invented decision row.
    - A raw decision whose payload hash differs from its action's is flagged.

    *Catches: an overclaimed interface; invented decisions.*
15. **Secrets.** A fixture with a known nonce, full payload hash, token hash, claim token, provider
    reference, preview and approve line: none of them appears in the Telegram reply, the terminal
    screen or the JSON. *Catches: approval material on a shared screen.*

*Closure and cancellation*

16. **Closed on a receipt.** `closure.how = receipt`, naming the action, the capability and the
    phase; the last revision's actor is `receipt`. *Catches: a closure with no proof shown.*
17. **Closed by the owner.** `/done` gives `closure.how = owner` and "closed by you". The
    `owner_done:` key is never shown. *Catches: the owner's word shown as a provider receipt, or a
    transport key leaked.*
18. **Unreadable receipt.** A raw closed row whose `receipt_id` is neither gives
    `closure.how = unreadable`, never "receipt" or "you". *Catches: a guessed closure.*
19. **Cancelled by a contact.** A cancel window whose messages are all someone else's gives:
    - a `link` with intent `cancel` and outcome `cancelled`, and `author` not recorded;
    - a `revision` to `cancelled` whose actor is `source`;
    - a source entry "from someone else" (quoted in the terminal);
    - nothing reads "you dismissed" or "closed by you".

    A task the owner dismissed (`owner_dismissed`) reads as the owner's. *Catches: every cancel
    shown as the owner's, or a contact's words shown as the owner's decision.*
20. **Set aside by John.** `expired_unanswered` reads as John's sweep, not the owner's. A later
    message that reopens the task gives a `reopened` link and revision. *Catches: a sweep shown as
    the owner's word.*

*Steps and reminders*

21. **Steps by origin.** A template step reads "from the travel template". A planner step of
    revision 2 reads "added by the planner" next to that revision's planner run. An owner step
    reads "added by you", with its label in the terminal. A step marked done shows when it last
    changed, and `step_history` is listed as not recorded. *Catches: a planner step shown as the
    owner's, or a step history invented.*
22. **Reminder kinds.** A derived reminder, a snooze, a `/remind` job and a follow-up of a waiting
    task are classified through the owners' prefix constants, with their states. A unit test pins
    the trail's constants equal to `SNOOZE_KEY_PREFIX`, `REMIND_KEY_PREFIX` and
    `FOLLOW_UP_KEY_PREFIX`. *Catches: re-spelled prefixes drifting from TV2-a.*

*Caps, length and time*

23. **200 events.** (Orchestrator decision, 29 Nov 2026: `MAX_TRAIL_ENTRIES` stays 400. At
    150 revisions, 150 links, 30 runs and 10 actions the trail is complete with `omitted = 0`; the
    200/200/30/10 shape (440 entries) checks the cap with an exact `omitted`.) An obligation with
    200 revisions, 200 links, 30 runs and 10 actions:
    - the JSON has all of them up to the cap, `omitted` exact, `complete = true`;
    - the terminal shows 40 entries and `… N more` with N exactly the rest;
    - Telegram shows the newest that fit and `… M earlier` with M exactly the rest.

    The report quotes the measured build time. *Catches: an unbounded screen; a dishonest count.*
24. **Telegram worst case.** Five evidence bullets with 40-character senders, a 120-character next
    step, six pending actions and the item 23 trail (the 150/150/30/10 shape, orchestrator decision, 29 Nov 2026):
    - the reply is at most `MAX_REPLY_CHARS` and carries no `clip_reply` marker;
    - the handle is the last line;
    - `minimal_reply` drops only the next-step line.

    The existing pins hold: no `evt_`, no "revision", no provider ID, no raw state code. *Catches:
    a reply clipped mid-trail; a trail line that minimal mode would leak.*
25. **Terminal default and verbose.** The default screen has no "revision". Verbose mode shows
    revision numbers, model IDs and episode budgets. *Catches: breaking the parity pin, or hiding
    the budget evidence entirely.*
26. **DST, 25 Oct 2026.**
    - Entries at `2026-10-25T00:30Z` and `01:30Z` render `02:30 CEST` and `02:30 CET` in Telegram
      and the terminal, in that order.
    - A source from `America/New_York` sent at `01:30Z` also shows the sender's `21:30` on 24 Oct
      in the terminal.
    - The JSON keeps the `Z` instants and the zone key.

    *Catches: UTC display, a fixed offset, or an order taken from wall time.*
27. **Out-of-range time.** A raw source event with a sent time in year 9999 renders "time out of
    range", and `/why` answers. *Catches: an `OverflowError` wedging `/why` (lessons).*
28. **Read cap.** With 501 revisions (a small cap injected), `complete = false`, and all three
    forms say "at least N more". *Catches: an overclaimed count after the read stopped.*

*Gaps, JSON, parity and the model*

29. **Named gaps.**
    - Every trail, including a new owner task with nothing else, names chat, owner facts, skill
      learning and briefing as keeping no run record, in all three forms.
    - No run entry has one of those roles.
    - A briefing notice about the task is an `action` entry only.

    *Catches: invented runs, or a silent omission.*
30. **JSON contract.**
    - `trail_to_json` has schema 1, and its entries match `trail.entries` one to one.
    - Instants are written by `_utc_text`.
    - `why_to_json` and `tasks_to_json` are byte for byte what they were for a fixture with steps
      (TV2-a item 22), and `test_appserver_api.py:473` passes unchanged.

    *Catches: drift between the model and its JSON; breaking the frozen app contract.*
31. **Parity and the owner's own messages.**
    - The Telegram reply (through the handler and through the Why button) and the terminal session
      render the same trail: the newest entries' times and phrases are in both, and the tap reply
      equals the command reply.
    - A task created from the terminal (`CLI_CHAT_ID`), the app (`APP_CHAT_ID`) and Telegram names
      its interface through `interface_of`.

    *Catches: two builders; every owner message labelled Telegram.*
32. **Never fed to the model (policy).**
    - No module under `src/pa/agents`, `src/pa/ingest`, `src/pa/skills`, `src/pa/workflows` or
      `src/pa/memory` imports `pa.obligations.trail`.
    - `trail.py`'s SQL text names none of the forbidden columns, except the one
      `json_extract(payload_json, '$.arguments.template')`.
    - A self-test proves each scan catches a planted hit.

    *Catches: the trail drifting into a prompt; a secret column selected later.*

**Check commands:**

```powershell
uv run ruff check . ; uv run ruff format --check . ; uv run pyright ; uv run pyright --pythonplatform Windows
uv run pytest tests/unit tests/policy tests/contract -q
uv run pytest tests/integration -q -k "trail or why or owner_commands or command_parity or telegram_buttons or john_cli_session or owner_cli or task_views_steps or appserver_api or task_handles"
uv run pytest tests/unit/test_traceability.py -q
```

Gate on exit codes, never on piped output (lessons). The full integration suite runs once, in the
integration owner's merge gate.

**Evidence required:**

- Test names per item, the real command tails with exit codes, and the list of files changed.
- Measured, numbers only:
  - the Telegram reply length for item 24's worst case, in characters;
  - the entry counts for item 23 in each form, and its build time;
  - the JSON size for item 23.
- The SQL of each read in `trail.py`, quoted in the report, so the reviewer can check owner scoping
  and the column rule without running anything.

**Existing tests to change on purpose, not loosen:** none expected. The pins listed under "Why" are
constraints on the new lines: `test_owner_commands.py:443-500`,
`test_telegram_buttons.py:221-250`, `test_command_parity.py:427-440`,
`test_notice_styling.py:376`, `test_cli_screens.py:406` and `test_appserver_api.py:473`. If any must
change, list it in the report as a deliberate change.

**Accepted limits:**

- The link author is not recorded (unless D2's migration lands).
- A step keeps only its latest state.
- The `cli` channel cannot tell the terminal from the app. An owner edit's interface is not stored.
- A chat reply blanked by erasure disappears from the trail.
- A run's seconds are wall time from its row, waits included. The episode's active seconds appear
  only in verbose mode and the JSON.
- Tool calls inside a preparation (MCP calls, staged research reads) are not itemised. The run's
  calls count them.

**Out of scope / follow-ups:**

- The API route and its contract amendment (D7), and H4b's timeline (Andrei).
- The app's agents route: roles from `RUN_LABEL_ROLES` instead of the role cards, and preparation
  and planner runs attributed to their task by episode and stage. It is the orchestrator's,
  in `appserver/views.py`.
- Recording the interface on decisions and obligation events (D1), and the link author (D2).
- Run records for the chat, owner facts, skill learning and briefing, which would turn the named
  gaps into entries.
- A step history (AD-37 section 5).
- Showing the H1b app confirmation code, if H1b stores one.

## Decisions (orchestrator, 27 Nov 2026)

D1 to D7 follow the recommendations in this brief: show the stored channel as it is ("terminal or
app" for `cli`; H1b's `app:`/`terminal:` audit prefixes are read once they exist); the link author
shows as "not recorded" plus each message's stored sender facts, with no migration 041; chat replies
that cite the task are listed by time and interface, never text; no quoted text in the Telegram short
form; no `--trail` flag before H4b; the caps of D6; and the orchestrator adds
`GET /api/v1/tasks/{id}/trail` and amends APP-api-v1 after H4a merges, before H4b.

The four app-server findings outside H4a (agents view role and task for `prepare-v1` and `plan-v1`
runs, the contract naming a missing `EpisodeRepository.list_runs`, erased citations dropped silently
in the task detail) go to the orchestrator's view slice with APP-5's gaps G2, G3 and G4.

## Implementer report

- Slice / branch / base → head commit: H4a / `slice/h4a-follow-through-trail` / base `8f770e3`
  (`integration/teacher-improvements`, TV2-a, H0, APP-5 and migration 041 merged) → head: the
  commit that carries this report (`H4a: add the follow-through trail`; `git log -1`).
- Files changed:
  - `src/pa/obligations/trail.py` (new): the frozen `Trail` and 14 entry records, `build_trail`, the
    closed code tables (run label to role, reason to actor, notice template to kind, reminder key to
    kind, gap roles, not-recorded facts), `clean_quote`, `abbreviate_hash`, `displayable`.
  - `src/pa/cli/views.py`: `trail_to_json` and `_entry_json` only; `WhyView`, `build_why_view`,
    `why_to_json`, `tasks_to_json` untouched.
  - `src/pa/cli/screens.py`: `draw_trail` and its phrase tables; `draw_why` untouched.
  - `src/pa/cli/session.py`: `_why` draws the trail after the why screen.
  - `src/pa/channel/commands.py`: `_why` (trail block before the handle; the evidence bullets'
    time guarded, see below), `TRAIL_REPLY_BUDGET`, the Telegram trail helpers.
  - `src/pa/channel/owner_text.py`: 121 `tr_*` keys in `LABELS`, English and Portuguese, nothing
    else.
  - `docs/delivery/traceability.toml`: the `H4a` entry.
  - Tests (all new): `tests/unit/test_trail_tables.py`, `tests/integration/test_trail.py`,
    `tests/integration/test_trail_erasure.py`, `tests/integration/test_trail_render.py`,
    `tests/integration/trail_support.py`, `tests/policy/test_trail_boundaries.py`.
- Contracts consumed / changes requested: consumed as listed in the brief. No change to
  `src/pa/core/`, migrations, `uv.lock`, action policy, `appserver/`, `cli/parser.py`,
  `cli/program.py` or `APP-api-v1.md`. Requested of the orchestrator: (1) the route
  `GET /api/v1/tasks/{id}/trail` (decision D7); (2) decide whether `voice.ACTION_PHRASES["unknown"]`
  ("sent, never confirmed") and `commands._ACTION_WORDS[UNKNOWN]` ("may have been sent, check it")
  should stop saying "sent": the existing pending-actions lines of `/why` and `draw_why` use them
  and sit next to trail lines that say "outcome unknown, not retried" (both outside H4a's paths).
- Commands run (real output tails; no pipe in any gate):
  - `uv run ruff check .` → `All checks passed!`, exit 0.
  - `uv run ruff format --check .` → `1146 files already formatted`, exit 0.
  - `uv run pyright` → `0 errors, 0 warnings, 0 informations`, exit 0; `--pythonplatform Windows`
    the same, exit 0.
  - `uv run pytest tests/unit tests/policy tests/contract -q` → `8151 passed, 152 skipped, 6
    warnings in 573.24s (0:09:33)`, exit 0 (run after the two fixes below).
  - `uv run pytest tests/integration -q -k "trail or why or owner_commands or command_parity or
    telegram_buttons or john_cli_session or owner_cli or task_views_steps or appserver_api or
    task_handles"` → `551 passed, 5730 deselected in 569.10s`, exit 0.
  - `uv run pytest tests/integration -q -k "why or trail or obligation or command_parity or cli"`
    → `731 passed, 1 skipped, 5549 deselected in 688.33s`, exit 0 (the skip is
    `test_john_memory_cli.py:350`, POSIX permission bits).
  - `uv run pytest tests/unit/test_traceability.py -q` → `3 passed`, exit 0.
  - An earlier run of the unit/policy/contract group failed two tests that this slice caused and
    that are fixed: `test_no_owner_facing_string_says_john_without_ai` (my labels said "John", now
    "John AI") and `test_no_colour_ansi_hex_or_glyph_literal_outside_the_theme_and_the_art` (glyph
    literals in `screens.py`, now `\u` escapes).
- Acceptance evidence (item → test; `T` = `tests/integration/test_trail.py`, `E` =
  `test_trail_erasure.py`, `R` = `test_trail_render.py`, `U` = `tests/unit/test_trail_tables.py`,
  `P` = `tests/policy/test_trail_boundaries.py`):
  1. flagship: `T::test_flagship_trail_joins_every_kind_in_time_order_with_roles_and_abbreviated_hash`,
     `R::test_the_telegram_reply_holds_the_trail_block_before_the_handle`
  2. `T::test_another_owners_task_is_none_and_their_rows_never_enter_this_trail`,
     `T::test_a_worker_context_is_permission_denied`; `/why` equals an unknown ID: the existing
     `test_owner_commands.py::test_why_for_another_owners_obligation_equals_an_unknown_id` (unchanged,
     green)
  3. `T::test_ids_and_revisions_that_share_a_prefix_never_borrow_each_others_rows`
  4. `T::test_roles_come_from_labels_and_a_digest_run_or_unknown_label_is_never_guessed`,
     `U::test_labels_map_to_roles_and_an_unknown_label_has_none`
  5. `T::test_building_never_writes_and_survives_a_writer_holding_the_lock`
  6. `E::test_an_erased_source_is_shown_as_erased_with_a_redaction_and_no_words`,
     `R::test_erased_content_leaves_no_word_in_any_form`
  7. `E::test_a_body_row_shared_with_a_retained_event_is_never_read_for_an_erased_one`
     (mutation check: with the retention test disabled this test and the two erased-source tests
     fail)
  8. `E::test_a_retracted_message_is_deleted_by_the_sender_and_never_quoted`,
     `E::test_a_message_on_a_revoked_connection_is_source_removed`,
     `E::test_a_message_whose_text_retention_dropped_is_text_no_longer_kept`
  9. `E::test_a_span_past_the_end_of_its_body_is_unquotable_not_an_error`,
     `E::test_a_citation_this_owner_cannot_read_is_unquotable`
  10. `E::test_redacted_actions_say_content_erased_keep_their_state_and_name_no_notice`
  11. `E::test_a_hostile_quote_is_one_clean_line_that_still_holds_its_words`,
      `R::test_a_hostile_quote_is_one_line_in_the_terminal_absent_in_telegram_null_in_minimal_json`
  12. `E::test_a_reply_that_cited_erased_content_is_blanked_and_not_listed_again`, and the reply text
      is absent from all forms in `R::test_erased_content_leaves_no_word_in_any_form`
  13. `T::test_unknown_stays_unknown_and_distinct_from_in_flight_and_not_sent`,
      `R::test_an_unknown_outcome_reads_unknown_and_not_retried_never_sent_in_all_three_forms`,
      `U::test_the_unknown_outcome_never_uses_a_word_for_sent_in_either_language`
  14. `T::test_every_kind_of_decision_is_recorded_with_its_stored_channel`,
      `R::test_decisions_name_their_stored_channel_and_never_the_terminal_alone`
  15. `R::test_no_secret_reaches_any_form` (12 planted markers across the Telegram reply, the
      terminal screen in verbose mode and the JSON)
  16. `T::test_closed_on_a_receipt_names_the_action_capability_and_phase`
  17. `T::test_closed_by_the_owner_never_shows_the_transport_key`,
      `R::test_a_task_the_owner_closed_reads_closed_by_you`
  18. `T::test_a_receipt_id_that_is_neither_is_unreadable_never_receipt_or_owner`
  19. `T::test_a_cancel_from_a_contact_is_the_sources_never_the_owners`,
      `T::test_a_task_the_owner_dismissed_reads_as_the_owners`,
      `R::test_closure_wording_is_the_owners_or_the_receipts_or_the_sources`
  20. `T::test_set_aside_by_john_is_the_sweep_and_a_later_message_reopens`
  21. `T::test_steps_keep_their_origin_and_a_changed_step_shows_when`,
      `T::test_minimal_replies_hide_the_owners_step_text`
  22. `T::test_reminders_are_classified_by_the_owners_key_prefixes_with_their_states`,
      `U::test_the_reminder_prefixes_are_the_owners_and_anything_else_is_derived`
  23. `T::test_a_few_hundred_events_are_all_kept_when_they_fit_the_view_model_cap`,
      `T::test_over_the_view_cap_the_head_and_the_newest_are_kept_with_an_exact_count`,
      `R::test_the_earlier_count_is_exact_and_the_newest_entries_are_the_ones_shown`,
      `R::test_the_terminal_shows_the_first_five_and_the_newest_thirty_five_with_an_exact_rest`.
      Deviation, see limitations: 200 + 200 + 30 + 10 is 440 entries, over D6's own cap of 400.
  24. `R::test_the_trail_fits_the_reply_budget_by_construction_in_the_worst_case`,
      `R::test_when_no_entry_fits_the_head_says_so_and_names_the_terminal`
  25. `R::test_the_default_screen_never_says_revision_and_verbose_shows_the_evidence`
  26. `R::test_the_repeated_hour_is_told_apart_and_ordered_by_instant`,
      `R::test_the_senders_own_time_and_zone_show_in_the_terminal_and_the_json_keeps_the_zone`
  27. `R::test_a_provider_time_in_year_9999_is_named_out_of_range_and_why_still_answers`
  28. `T::test_a_table_past_the_read_cap_marks_the_trail_incomplete`,
      `T::test_the_first_evidence_ref_is_always_read_even_over_the_cap`,
      `R::test_a_read_that_hit_its_cap_says_at_least_in_all_three_forms`
  29. `T::test_every_trail_names_the_four_roles_with_no_run_record_and_no_run_has_one`,
      `R::test_a_new_task_names_the_gaps_in_all_three_forms`
  30. `R::test_the_json_has_schema_one_and_one_object_per_entry`,
      `R::test_why_and_tasks_json_are_what_they_were`; `test_appserver_api.py` is green unchanged;
      `git diff` shows no change to `why_to_json`, `tasks_to_json`, `WhyView` or `draw_why`
  31. `R::test_the_session_and_the_telegram_reply_render_the_same_newest_entries`,
      `R::test_the_why_button_sends_the_command_reply_trail_and_all`,
      `T::test_the_owners_own_message_names_its_interface`,
      `T::test_a_reply_that_cited_the_task_is_listed_with_its_questions_interface`
  32. `P::test_no_model_side_module_imports_the_trail`, `P::test_the_trail_selects_no_secret_column`,
      `P::test_the_trail_reads_only_and_never_matches_an_id_with_like`,
      `P::test_the_trail_imports_no_model_or_network_code`, and the self-tests
      `P::test_the_column_scan_catches_each_forbidden_column`,
      `P::test_the_import_scan_catches_every_spelling`,
      `P::test_the_write_and_like_scans_catch_planted_statements`
  Pins the new lines had to keep: `test_owner_commands.py:443-500`, `test_telegram_buttons.py:221-250`,
  `test_command_parity.py:427-440`, `test_notice_styling.py:376`, `test_cli_screens.py:406`,
  `test_appserver_api.py:473` all pass unchanged; no existing test was edited.
- Failure cases covered / not covered: covered: cross-owner text keys, a worker context, shared
  ID and revision prefixes, a digest run and unknown labels, a read-only guarantee with a second
  writer holding the lock, erased, retracted, removed, dropped and unquotable sources, a shared body
  row, redacted actions with `unknown` kept, hostile quote text, a blanked reply, unknown /
  in-flight / not-sent outcomes, every decision kind, planted secrets, unreadable receipts, a
  contact's cancel, a sweep, steps by origin, reminder prefixes, caps (view and read), DST on
  25 Oct 2026, a year-9999 provider time, the reply budget, minimal mode. Not covered: a Portuguese
  render of the whole Telegram block (only the label tables are pinned in both languages: the
  Telegram reply is English because `/why` takes no language today); `edit_interface` and the link
  author (not stored); an `app:`/`terminal:` decision audit prefix (H1b has not shipped it).
- Limitations, assumptions, open questions:
  - **Item 23's numbers overshoot D6.** 200 revisions + 200 links + 30 runs + 10 actions are 440
    entries and `MAX_TRAIL_ENTRIES` is 400, so "omitted = 0" cannot hold for them. The test of
    "omitted = 0, complete = true" uses 150 + 150 + 30 + 10; the 200-shape test checks the cap
    (first 10, newest 390, `omitted` exact). Orchestrator: keep the cap and the shape, or raise one.
  - **Fixed in `_why`, in scope:** the existing evidence bullets called `StyledBuilder.moment` on a
    provider time with no range check, so a source observed at year 9999 raised `OverflowError` and
    wedged `/why` (found by item 27's test). They now say "time out of range".
  - Reads use one bound JSON array and `json_each(?)` for every ID list instead of the brief's
    batches of 500 (as `StepRepository.steps_by_obligation` does); no statement text is built from
    an ID and no list can reach SQLite's variable limit.
  - The builder reads in one `BEGIN` deferred read transaction on `store.db.reader()` (one
    snapshot). `ObligationRepository.get(conn, ...)` replaces `ObligationService.get_obligation`
    inside it (the same owner-scoped read); `build_trail`'s `now` argument is accepted and unused.
  - Telegram's trail is built with `minimal=True` always, so no source body is read for it;
    minimal replies hide titles and step text in the terminal as specified.
  - The Telegram block is English only (`/why` has no language today); every label also exists in
    Portuguese and is pinned (`U::test_every_trail_label_exists_in_english_and_portuguese`).
  - A cancelled task's closure entry uses `source` for a window-driven cancel and `unreadable` when
    no code value explains it; a closed task never shows `source`.
  - Constants whose owner pulls model code in are copied and pinned: run labels, attempt bound,
    stage names, `request_key`, `plan_stage`, `clean_quote` (= `commands.clean_line`).
  - `payload_hash` is None once an action is redacted (an abbreviated hash of erased text would
    still help a guesser).
  - Measured (numbers only; Windows laptop, this checkout, cold then warm second build): item 23
    shape 150/150/30/10 → 359 entries, `omitted` 0, `complete` True, build 42 ms then 15 ms, JSON
    64,595 bytes, terminal 40 entry lines and "… 319 more" (359 - 40), Telegram reply 1,496
    characters with 22 trail lines and "… 337 earlier" (359 - 22). Shape 200/200/30/10 → 400
    entries kept, `omitted` 59, `complete` True, build 38 ms then 57 ms, JSON 68,862 bytes,
    terminal "… 419 more" (459 - 40), Telegram "… 437 earlier" at 1,496 characters. Item 24's
    worst case reply: 1,466 characters (limit 1,500), no clip marker, handle last.
  - The SQL of every read in `trail.py` (all filter `owner_id = ?`; `X` = "ORDER BY ... DESC LIMIT
    cap+1" and a `COUNT(*)` of the same FROM/WHERE when the table overflowed; no ID is compared
    with `LIKE`, prefixes use `substr(col, 1, ?) = ?`):
    - `obligation_events`: `SELECT revision, from_state, to_state, reason, window_id,
      evidence_json, recorded_at FROM obligation_events WHERE owner_id = ? AND obligation_id = ?`
      (newest first; revision 1 always read).
    - `obligation_links`: `SELECT window_id, intent, outcome, revision, recorded_at FROM
      obligation_links WHERE owner_id = ? AND obligation_id = ?` X.
    - `obligation_redactions`: `SELECT obligation_revision, source_event_id, recorded_at FROM
      obligation_redactions WHERE owner_id = ? AND obligation_id = ?` X.
    - sources: `SELECT e.event_id, e.provider_id, e.event_kind, e.from_me, e.forwarded,
      e.retention, e.observed_at, e.anchor_json, e.resource_id, e.content_hash, c.provider,
      c.state AS connection_state, EXISTS (SELECT 1 FROM source_bodies b WHERE b.owner_id =
      e.owner_id AND b.content_hash = e.content_hash) AS has_body, EXISTS (SELECT 1 FROM
      source_retractions r WHERE r.owner_id = e.owner_id AND r.event_id = e.event_id) AS retracted
      FROM source_events e JOIN connections c ON c.owner_id = e.owner_id AND c.connection_id =
      e.connection_id WHERE e.owner_id = ? AND e.event_id IN (SELECT value FROM json_each(?))`;
      then, only for an event found retained, with a body row and a readable citation:
      `validate_evidence(conn, ctx, ref, publishing=False)` and `SELECT body FROM source_bodies
      WHERE owner_id = ? AND content_hash = ?` with that event's own hash.
    - runs (each `SELECT r.run_id, r.status, r.prompt_version, r.model_id, r.model_calls,
      r.started_at, r.ended_at, r.failure_category, r.failure_stage, r.episode_id, e.calls_used,
      e.max_calls, e.active_ms_used, e.max_active_ms FROM runs r LEFT JOIN episodes e ON
      e.owner_id = r.owner_id AND e.episode_id = r.episode_id WHERE r.owner_id = ? AND ...`):
      triage `r.window_id IN (SELECT value FROM json_each(?)) AND substr(r.prompt_version, 1, ?) =
      ?`; preparation `r.prompt_version = ? AND r.episode_id IN (SELECT value FROM json_each(?))`;
      preparation stages `r.prompt_version = ? AND (substr(r.failure_stage, 1, ?) = ? OR ... x3)`;
      planner `r.prompt_version = ? AND substr(r.failure_stage, 1, ?) = ?`. The keys read from
      these are re-parsed in Python and must equal the owner's exact spelling.
    - `specialist_runs`: `SELECT request_key, episode_id FROM specialist_runs WHERE owner_id = ?
      AND substr(request_key, 1, ?) = ?` X.
    - `preparations`: `SELECT proposal_id, obligation_revision, state, created_at FROM preparations
      WHERE owner_id = ? AND obligation_id = ?` X.
    - steps: `StepRepository.steps(conn, owner, obligation_id)` (at most 20).
    - `jobs`: `SELECT job_id, dedupe_key, run_at, state, obligation_revision, created_at FROM jobs
      WHERE owner_id = ? AND obligation_id = ? AND kind = 'obligation_reminder'` X.
    - `actions`: `SELECT action_id, capability, json_extract(payload_json,
      '$.arguments.template') AS template, origin, approval_mode, state, payload_hash,
      obligation_revision, redacted, cancel_reason, created_at, expires_at FROM actions WHERE
      owner_id = ? AND (obligation_id = ? OR task_ref = ?)` X.
    - ledger, each `WHERE owner_id = ? AND action_id IN (SELECT value FROM json_each(?))` X:
      `approval_decisions` (action_id, decision, channel, payload_hash, received_at),
      `confirmation_tokens` (action_id, channel, payload_hash, issued_at, consumed_at, outcome;
      `AND outcome IS NOT NULL`), `approval_reissues` (reissue_id, action_id, channel,
      reissued_at), `dispatch_attempts` (action_id, attempt, outcome, failure_category,
      claimed_at, finished_at), `action_receipts` (action_id, capability, phase, origin, verifier,
      observed_at).
    - closure: `SELECT action_id, capability, phase FROM action_receipts WHERE owner_id = ? AND
      receipt_id = ?`.
    - chat: `SELECT a.seq, a.created_at, qe.resource_id FROM conversation_turns a JOIN
      conversation_turns q ON q.owner_id = a.owner_id AND q.seq = a.reply_to_seq JOIN
      source_events qe ON qe.owner_id = q.owner_id AND qe.event_id = q.event_id WHERE a.owner_id =
      ? AND a.role = 'assistant' AND EXISTS (SELECT 1 FROM json_each(a.cited_json) j WHERE j.value
      = ?)` X (value `obligation:<id>`, exact).

### Review fixes (29 Nov 2026, one round, after the four-layer review)

1. Telegram budget floor: `_add_trail` adds nothing when `room` cannot hold the head and the
   "not recorded" line, so the handle stays last and `clip_reply` never cuts. Tests: no room, the
   floor, a reply with five evidence lines and five action lines and a long next step, and every
   room from 0 to 1,500 in English and Portuguese (the block never exceeds its room).
2. A minimal build decides from stored facts only: no `validate_evidence`, no `SELECT body`. Test
   uses a traced reader: none for minimal, quote for full.
3. Boundary scan: relative imports resolved; `agents`, `ingest`, `skills`, `workflows`, `memory`,
   `ops`, `mcp_client`, `web` and `channel/tap_handler.py` scanned for the module and for
   `build_trail`, `trail_to_json`, `draw_trail`, `OwnerCommandKind.WHY`; `*` rejected in SQL
   (`COUNT(*)` allowed); the write check runs over every string literal; `trail.py` never names
   `writer`. Each rule has a planting self-test. **One existing file trips the scan:**
   `channel/tap_handler.py` uses `OwnerCommandKind.WHY` (the Why button builds a `/why` command and
   sends the handler's reply; that is how it gets the trail). I did not allowlist it silently: it is
   the single entry of `KNOWN_USES` in the test, a test pins that it is still exactly that one name,
   and any other name in that file fails. Your call whether to keep it.
4. Backstop: `ValueError`, `KeyError`, `LookupError` and `OverflowError` from the build or wording give
   one line (`tr_unavailable` en/pt; terminal "Follow-through unavailable: a stored value could not
   be read.") in both renderers; `PaError` still propagates. Tested by making `build_trail` raise
   each kind, and a `PaError`.
5. `_attempt_episodes` marks the build incomplete (`at_least`, not added to what the revisions table
   already counted) when its window misses revision 1.
6. Weak tests: literal expected dicts for `why_to_json` and `tasks_to_json`; the parity test checks
   the newest three entries' Brussels clocks in both forms; the read-only test checks
   `total_changes == 0` on every reader connection.
7. Brief items 23 and 24 amended (orchestrator decision, 29 Nov 2026).

Commands (no pipe in the gate): trail files (`test_trail*.py`, `test_trail_tables.py`,
`test_trail_boundaries.py`) `162 passed in 47.02s`; `test_owner_commands.py`,
`test_telegram_buttons.py`, `test_command_parity.py` `182 passed in 204.47s`;
`uv run pytest tests/unit tests/policy -q` `7114 passed, 140 skipped, 6 warnings in 402.56s`,
exit 0; `uv run ruff check .` exit 0; `uv run ruff format --check .` `1146 files already
formatted`, exit 0; `uv run pyright` `0 errors, 0 warnings, 0 informations`, exit 0. Contract group
and the wide integration selection not run, as agreed.

## Review

- **Verdict:** approve. Blind, edge, acceptance and security layers all approved on `2a82b3c`, with
  no blocking finding. One fix round followed (`99d3e42`).
- **Findings, all fixed in `99d3e42`:**
  - patch (blind, edge), `commands._add_trail`: the Telegram block had no floor, so a long base
    reply could push the handle past 1,500 characters and `clip_reply` would cut it. Now the block
    is left out when the head plus the "not recorded" line do not fit.
  - patch (security), `trail._text_state`: the minimal build read every cited body through
    `validate_evidence` and then discarded it. Now it decides from stored facts only. Under
    minimal, an unquotable span reads "kept", because no quote is shown either way.
  - patch (security), `tests/policy/test_trail_boundaries.py`: the scan covered direct imports in
    five packages only, missed `SELECT *`, and checked writes only in strings that contained
    SELECT, FROM or WHERE. Now:
    - it resolves relative imports, scans `ops`, `mcp_client`, `web` and `tap_handler.py`, and
      looks for the trail names;
    - it rejects `*` and checks writes in every literal;
    - every rule has a planting self-test.
    - The Why button in `tap_handler.py` (`OwnerCommandKind.WHY`) is the one known use. It is an
      owner tap, never the model, so it is kept by orchestrator decision, and a test pins it as the
      only one.
  - patch (security, edge): an unexpected stored value now gives one typed "trail unavailable"
    line in both `_why` renderers. `PaError` still propagates.
  - patch (edge), `_attempt_episodes`: a revision window that misses revision 1 now marks the
    build incomplete.
  - patch (acceptance): `why_to_json` and `tasks_to_json` are pinned by literal dicts, the parity
    test compares Brussels clocks, and the read-only test checks `total_changes`.
  - Item 23 against D6: the cap stays at 400. Items 23 and 24 were amended (orchestrator decision,
    29 Nov 2026).
- **Deferred, named follow-ups:**
  - **The unknown-outcome wording** (orchestrator follow-up): `voice.ACTION_PHRASES["unknown"]`
    ("sent, never confirmed") and `commands._ACTION_WORDS[UNKNOWN]` ("may have been sent, check
    it") sit on the same `/why` screen as the trail's "outcome unknown, not retried". The first
    claims an effect nobody knows happened. Change both, and extend
    `test_the_unknown_outcome_never_uses_a_word_for_sent` over the whole screen.
  - **The D7 route** `GET /api/v1/tasks/{id}/trail`:
    - it must take `minimal` from the owner's setting and stay behind the owner session;
    - `trail_to_json` shows more than the default terminal (full action ID, `reason`, `model_id`,
      provider, zone), none of it secret.
  - **Scans that grow with the data** (`_chat_replies` over the owner's assistant turns, `_runs`
    `substr` filters, `_actions` `OR`): add an index only if measured slow. The item 23 shape
    built in 38 to 57 ms.
  - **Shared triage runs:** one triage run that touched several tasks shows on each task's trail.
    That is intended ("runs that touched the task").
  - **`omitted` is a lower bound** when runs come from several capped queries. The renderers already
    say "at least".
- **Verified vs assumed:**
  - Read by the orchestrator: the fix diff (`commands.py`, `trail.py`).
  - The reviewers ran only the trail files and the pins, because the machine was shared.
  - The implementer's full unit, policy and contract groups (`8151 passed`) and the integration
    selections (`731 passed`) ran on `2a82b3c`. The fix round ran unit and policy (`7114 passed`).

## Integration (orchestrator)

- **Merged as commit** `19546c7` on `integration/teacher-improvements`.
- **Checks on the integrated commit:**
  - trail files `162 passed in 53.81s`, exit 0;
  - `uv run ruff check .` `All checks passed!`.
  - The full gate runs once the H1a and H5a part B1 merges are in.
- **Ledger updated** (`docs/delivery/status.md`): at the wave's record step.

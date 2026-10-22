# Slice D3-fixture — synthetic chat intake, owner router, trigger windows and `pa fixture run`

## Brief

| Field | Value |
|---|---|
| Package / tasks | D3.2 (fixture part), D3.5 (owner routing), D3.2/D4.1 window delta, D2.5 (fixture run); plan 24.2 "Owner commands", 24.3 "Conversation windows", section 9 rows 1–2; AD-2, AD-9, H-5, H-6 |
| Human owner / reviewer | Andrei (D3) / Rodrigo reviews the owner-routing seam |
| Base commit | given by the orchestrator when the slice starts (`main`) |
| Branch | `slice/d3-fixture-chat-router` |
| Mode | fixture only |

**Goal (one sentence):** a synthetic chat file becomes stored source events, owner control
messages are recognised only when they are strict top-level commands from the owner on the
control chat, and the Christmas chat closes into one trigger window with one triage job — runnable
as `pa fixture run`.

**Allowed paths:**

- `src/pa/connectors/` (new): `__init__.py`, `base.py` (the `InboundMessage` transport record and
  adapter protocol), `fixture_chat.py` (synthetic adapter).
- `src/pa/channel/` (new): `__init__.py`, `owner_router.py`.
- `src/pa/ingest/` (new): `__init__.py`, `windows.py` (pure window policy).
- `src/pa/db/windows.py` (new repository). **No migration**: migration 002 is already on the
  base commit; read it before writing the repository.
- `src/pa/app.py` (add `fixture run`).
- `sim/fixtures/chat/christmas.json` (new).
- `tests/unit/test_owner_router.py`, `tests/unit/test_windows.py`,
  `tests/contract/test_fixture_chat.py`, `tests/integration/test_window_store.py`,
  `tests/integration/test_clean_fixture_start.py`.

**Frozen contracts consumed:** `pa.core` contract v1.3 at the base commit (`JobKind.TRIAGE_WINDOW` added), in particular
`OwnerCommand`, `OwnerCommandKind`, `ConversationWindow`, `WindowLimits`, `WindowState`,
`WindowCloseReason`, `SourceEvent`, `TemporalAnchor`, `JobKind`, `TrustedContext`,
`issue_trusted_context`, `content_hash`, `stable_key`, `VirtualClock`. The D2.3 store API in
`pa.db`: `open_store(path) -> Store` (`pa.db.store`); `Store.connections.register_connection(ctx, connection, now)`, `set_connection_state(ctx, connection_id, state, now)`, `get_connection`; `Store.events.record_source_event(ctx, event, body) -> bool`, `get_event`, `find_event`, `list_events`, `get_body`; `Store.jobs.materialize_jobs(ctx, now, capacity=1000)`, `lease_next(ctx, worker_id, now, lease_for)`, `complete(ctx, job_id, worker_id, outcome, now)`, `get_job`, `list_jobs`; `Store.writer.transaction()` for any new write (one short synchronous transaction; no I/O inside); migration 002 (windows tables and the `triage_window` job kind), written by the orchestrator. Do not change `src/pa/core/` or existing `pa.db` modules; if you
need a schema or contract change, stop and report.

**Design decisions already made (follow them):**

1. **`InboundMessage`** (in `connectors/base.py`): connection ID, provider message ID, revision,
   chat ID, sender handle, sent-at (aware) and sender zone, text, `forwarded: bool`,
   `quoted_message_id: str | None`, `edited: bool`, `from_me: bool`. It is transport metadata as
   the adapter observed it; nothing in the text can change these flags.
2. **Owner router** (`channel/owner_router.py`): input is an `InboundMessage` plus a trusted
   `OwnerChannelConfig` (owner ID, owner handle, control chat ID) that comes from runtime
   configuration, never from source text or a model. Output is exactly one of: an
   `OwnerCommand`; "source content" (pass to intake); or a typed rejection (`PaError` category
   `AMBIGUOUS` or `PERMISSION_DENIED`). Rules:
   - Only messages from the owner handle **on the control chat** can be commands. The same text in
     any other chat, or from anyone else, is source content.
   - The whole message must match the grammar; the command starts at the first character; one
     line; no surrounding text. Grammar: `/status`, `/tasks`, `/why <id>`, `/correct <text>`,
     `/pause <connection_id>`, `/resume <connection_id>`, `/deny <action_id>`,
     `/approve <action_id> <sha256:64hex> <nonce>`.
   - Forwarded, quoted (`quoted_message_id` set) or edited messages are never commands, even from
     the owner on the control chat: reject with `PERMISSION_DENIED`.
   - A replayed provider message ID (seen before) is rejected with `PERMISSION_DENIED`; keep the
     seen-ID check behind a small protocol with an in-memory implementation for this slice.
   - A bare confirmation from the owner on the control chat ("yes", "sim", "ok", "approve", case
     and punctuation insensitive) is rejected as `AMBIGUOUS` with a message asking for the exact
     action ID; it never maps to an action.
   - Any other owner text on the control chat that is not a command is a typed `INVALID_INPUT`
     rejection (it is not source content of a selected chat).
3. **Synthetic adapter** (`connectors/fixture_chat.py`): reads a JSON fixture of chats and
   messages and yields `(InboundMessage)`; a second function normalises a routed source message to
   `(SourceEvent, body)`: `event_kind` message/edit/delete from the fixture, `revision` from the
   fixture, `revision_authority = provider_ordered`, `anchor` = INSTANT at the provider timestamp
   in the sender's zone with `provider_timestamp` provenance (a missing zone stays `None`, never
   defaulted), `observed_at` from the injected clock, `content_hash = content_hash(text)`,
   `author_handle` = sender handle, `resource_id` = chat ID.
4. **Window policy** (`ingest/windows.py`, pure, no I/O): `admit(window | None, event, body_bytes,
   limits) -> (window, closed | None)` appends the event in arrival order and closes the window at
   once when it reaches `max_messages` or `max_bytes`; `due_to_close(window, now, limits)` returns
   `quiet` when `now - last_event_at >= quiet_ms` and `max_age` when `now - opened_at >=
   max_age_ms`. Window times use `observed_at` (first observation), not source timestamps. One
   open window per (owner, connection, chat).
5. **Window persistence** (`db/windows.py` over migration 002's `conversation_windows` and
   `window_events` tables): admitting an event and closing a window each happen in one short
   writer transaction. Closing a window creates its job in the same transaction:
   `kind = JobKind.TRIAGE_WINDOW`, `source_event_id` = the window's last event, connection and
   generation from that event, dedupe key `stable_key(JobKind.TRIAGE_WINDOW, owner_id,
   window_id)`. Insert it with `JobRepository.insert_job(conn, job)` inside your transaction (it
   returns False on a duplicate dedupe key); do not write a second job INSERT.
6. **Processing an event job:** leasing a `triage_source_event` job admits that event to its
   chat's window (deterministic, **no model call**) and completes the job. A
   `close_due_windows(ctx, now)` tick closes due windows. An event already in a window is not
   admitted twice.
7. **`pa fixture run [--db PATH]`:** fixture mode only; trusted context from
   `issue_trusted_context(OwnerId("owner_fixture"), TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)`.
   Loads `sim/fixtures/chat/christmas.json`, routes every message, records source content, drains
   event jobs, advances a `VirtualClock` past the quiet period, closes due windows and prints the
   event IDs, the window ID with its ordered events, and the window's triage job ID. A second run
   prints the same IDs and creates nothing.
8. **Fixture content** (synthetic only): one selected family chat with "Vens cá a casa no Natal?"
   from a contact handle at 19:02 Europe/Brussels and "Sim, depois dos exames. Vejo voos amanhã."
   from the owner handle at 19:05 on 24 October 2026; and one owner control chat with `/status`.
   Handles are obviously fake (e.g. `+00 000 000 001`).

**Forbidden in this slice:** model calls or triage logic (S5); changes to `src/pa/core/`, any
migration, `pyproject.toml`, `uv.lock`; a generic send or reply capability; live WhatsApp;
GPU runs; real names, numbers or chat text.

**Acceptance behaviour** (each item must map to a test):

1. Owner on the control chat sending `/status` → `OwnerCommand(kind=status)` with the trusted
   owner ID from config, the provider message ID and receive time.
2. `/approve` with action ID, hash and nonce → approve command; missing or malformed hash/nonce →
   `INVALID_INPUT`, never a partial approval.
3. A contact (not the owner) on the control chat sending `/approve ...` → not a command.
4. The owner sending `/approve ...` in the family chat → source content, not a command.
5. Forwarded, quoted and edited owner messages containing a valid `/approve ...` →
   `PERMISSION_DENIED`.
6. "approved" or "/approve ..." inside a longer message, or with leading text → not a command.
7. A replayed provider message ID → `PERMISSION_DENIED`.
8. Owner "yes" / "Sim!" / "ok" on the control chat → `AMBIGUOUS`.
9. The adapter yields anchors in the sender's zone; a message sent 23:58 Brussels on 24 Oct has
   anchor local date 24 Oct even when observed after midnight; a fixture message with no zone has
   `anchor.zone is None`.
10. Window: two messages 3 minutes apart then 60 s quiet → one window with both events in order,
    closed `quiet`; 21 quick messages → the first window closes at 20 (`max_messages`) and the 21st
    opens a new one; one 17 KiB message closes its window `max_bytes`; a slow trickle closes at 5
    minutes (`max_age`).
11. Window persistence: admitting the same event twice leaves one membership row; two open
    windows for one chat are impossible (constraint); an exception while closing rolls back both
    the close and the job.
12. `pa fixture run` twice from a fresh `--db`: identical IDs, one window containing both Christmas
    messages in order, exactly one window triage job, and no rows created by the second run.
13. No model is called anywhere in this slice (test with `ALLOW_MODEL_REQUESTS = False`, already
    the default in `tests/conftest.py`).

**Check commands:**

```powershell
uv sync --locked
uv run ruff check . ; uv run ruff format --check . ; uv run pyright
uv run pytest tests/unit/test_owner_router.py tests/unit/test_windows.py tests/contract/test_fixture_chat.py tests/integration/test_window_store.py tests/integration/test_clean_fixture_start.py -q
uv run pytest -q
uv run pa fixture run --db $env:TEMP\pa-fixture-check.db ; uv run pa fixture run --db $env:TEMP\pa-fixture-check.db
```

**Evidence required:** test name per acceptance item, real command tails, the two `pa fixture
run` outputs, base → head commit.

**Out of scope / follow-ups:** triage and obligations (S5); invalidating pending effects on
edit/delete (needs effects, D6); live WhatsApp (D3.2 live, owner present); persisted replay
protection beyond the in-memory seen-ID set (D6 with approvals).

## Implementer report

**Slice / branch / base to head:** D3-fixture / `slice/d3-fixture-chat-router` / `52b0eef` to the commit that adds this report (code head `8663995`; commits `e54afe2` D3.5, `4d5aa9d` D3.2, `8663995` D2.5).

**Files changed**

- `src/pa/connectors/base.py`, `__init__.py`: `InboundMessage` (brief fields plus `deleted`) and the `ChatAdapter` protocol.
- `src/pa/connectors/fixture_chat.py`: JSON fixture adapter (`load_fixture`, `FixtureChat.messages()`), `normalise()` to `(SourceEvent, body)` with deterministic event IDs.
- `src/pa/channel/owner_router.py`, `__init__.py`: `OwnerChannelConfig`, `OwnerRouter`, `SourceContent`, `SeenMessageStore` protocol and `InMemorySeenMessages`.
- `src/pa/ingest/windows.py`, `__init__.py`: pure `admit`, `due_to_close`, `close_deadline`, `close_window`, `window_id_for`.
- `src/pa/db/windows.py`: `WindowRepository` (`admit_event`, `close_due_windows`, `process_event_jobs`, reads) over migration 002.
- `src/pa/app.py`: `pa fixture run [--db PATH]`; `Settings()` is now built only for `doctor` and `probe`.
- `sim/fixtures/chat/christmas.json`: synthetic Christmas chat plus the owner control chat.
- Tests: `tests/unit/test_owner_router.py`, `tests/unit/test_windows.py`, `tests/contract/test_fixture_chat.py`, `tests/integration/test_window_store.py`, `tests/integration/test_clean_fixture_start.py`.

**Contracts consumed / changes requested:** consumed `pa.core` v1.3 and the D2.3 store API as listed in the brief; `JobRepository.insert_job` is used for the window job. No frozen file changed. Requested (not blocking): `JobRepository.lease_next` has no job-kind filter, so intake cannot lease only `triage_source_event` jobs. `process_event_jobs` works around it by leasing only while a due event job is pending (checked with a read query); if a window job is ever leased by mistake it is skipped and its lease expires. A `kinds=` argument on `lease_next` would remove the workaround.

**Decisions to review**

- `InboundMessage` has an extra `deleted: bool` so edit and delete are both transport facts; `edited` and `deleted` together is refused.
- The router reads owner standing from the sender handle only (exact string match) and ignores `from_me`: the owner's own messages in the family chat also carry `from_me`.
- The provider-message-ID check runs after the forwarded/quoted/edited/deleted checks and before parsing, so every evaluated owner message on the control chat, even a rejected one, uses up its ID.
- Nonce grammar is `[A-Za-z0-9_-]{8,128}`; IDs are `[A-Za-z0-9_.-]{1,128}`; hash is `sha256:` plus 64 lowercase hex. Commands are lowercase, single-spaced, one line; `/correct` text is at most 1000 characters. A message starting with `/` that does not match is `INVALID_INPUT`, as is other owner text on the control chat. Bare confirmations are checked after that, so `/approve` alone is `INVALID_INPUT` and `approve` is `AMBIGUOUS`.
- Event, window and window-job IDs are derived from event identity, so a second run, or a run on another fresh database, gives the same IDs.
- Window `closed_at` for quiet and max-age closes is the policy deadline (`last_event_at + quiet` or `opened_at + max_age`), not the tick time. Window time uses `observed_at` throughout. `admit` returns `(window_after, closed_or_None)` where `closed` is the same window when a size limit closed it.
- `admit_event` closes a window only on the size limits. Quiet and max-age closing belongs to `close_due_windows` (the brief's "two messages 3 minutes apart then 60 s quiet gives one window" requires this). Consequence: a worker must run the tick before admitting events after being idle, or events from different bursts can share a window until a limit is reached.
- The fixture file carries the owner handle and control chat (`owner_channel` block); the CLI builds `OwnerChannelConfig` from it. The control chat is `selected: false`, so a contact message there is routed as source content but dropped by intake; only selected chats are recorded.
- `pa fixture run` without `--db` uses `PA_DATA_DIR` if set, else the temp folder; it never reads `Settings().data_dir`.
- Output prints IDs, provider message IDs, chat IDs and states only, never message text.

**Commands run (real tails)**

- `uv sync --locked`: ok.
- `uv run ruff check .`: `All checks passed!`
- `uv run ruff format --check .`: `65 files already formatted`
- `uv run pyright`: `0 errors, 0 warnings, 0 informations`
- `uv run pytest tests/unit/test_owner_router.py tests/unit/test_windows.py tests/contract/test_fixture_chat.py tests/integration/test_window_store.py tests/integration/test_clean_fixture_start.py -q`: `172 passed in 3.73s`
- `uv run pytest -q`: `337 passed, 3 deselected in 82.28s (0:01:22)`
- `uv run pa fixture run --db <temp>\pa-fixture-check.db`, twice from a fresh file, both exit 0 and byte-identical:

```
owner command status (recognised, not executed here)
events:
  evt_7e90a763ffce9962c93db40f0ea92895 chat_family_demo fx_msg_001 rev 1
  evt_e6575cf1bb78ff92ca65717974305e36 chat_family_demo fx_msg_002 rev 1
window win_e700b49573024b3b97125fdea31548fb closed (quiet) chat_family_demo
  1. evt_7e90a763ffce9962c93db40f0ea92895 fx_msg_001
  2. evt_e6575cf1bb78ff92ca65717974305e36 fx_msg_002
triage job job_1f61c55c5dcfb05563bfa9b35c72d1a1 triage_window pending
```

**Acceptance evidence**

1. `test_owner_router.py::test_status_from_the_owner_on_the_control_chat_is_a_command`, `test_the_receive_time_is_the_injected_clock_not_the_sent_time`.
2. `test_approve_carries_the_action_the_hash_and_the_nonce`; `test_malformed_approve_or_deny_is_invalid_input_never_a_partial_approval` (15 malformed cases).
3. `test_a_contact_on_the_control_chat_is_source_content_not_a_command`.
4. `test_the_owner_in_another_chat_is_source_content_not_a_command`.
5. `test_a_forwarded_quoted_edited_or_deleted_owner_message_is_permission_denied` (each flag separately, with `/approve` and `/status`), plus the non-command forwarded case.
6. `test_text_that_is_not_exactly_one_command_is_not_a_command` (24 texts), `test_leading_text_is_invalid_input_not_a_guess`, `test_the_same_text_in_the_family_chat_is_source_content`.
7. `test_a_replayed_provider_message_id_is_permission_denied` and three sibling replay tests.
8. `test_a_bare_confirmation_is_ambiguous_and_asks_for_the_action_id` (11 texts incl. `Sim!`, `ok`).
9. `test_fixture_chat.py::test_a_message_sent_2358_in_brussels_has_the_local_date_of_the_24th_even_when_observed_later`, `test_a_message_without_a_zone_keeps_none_and_the_date_stays_unknown`, `test_the_zone_is_the_senders_not_the_owners`.
10. `test_windows.py::test_two_messages_three_minutes_apart_then_sixty_quiet_seconds_close_as_quiet`, `test_the_twentieth_message_closes_the_window_and_the_twenty_first_opens_another`, `test_a_seventeen_kibibyte_message_closes_its_window_as_max_bytes`, `test_a_slow_trickle_closes_at_five_minutes_as_max_age_not_quiet`; repository level in `test_window_store.py` (same four shapes).
11. `test_window_store.py::test_admitting_the_same_event_twice_leaves_one_membership_row`, `test_two_open_windows_for_one_chat_are_impossible`, `test_a_failure_while_closing_a_due_window_rolls_back_both_the_close_and_the_job`, `test_a_failure_while_closing_on_admission_rolls_back_the_close_the_job_and_the_event`.
12. `test_clean_fixture_start.py::test_a_second_run_prints_the_same_ids_and_creates_nothing` (full table snapshot equal), `test_a_fresh_run_stores_the_two_christmas_messages_and_one_window_with_one_job`, `test_two_fresh_databases_give_the_same_event_window_and_job_ids`.
13. `test_the_model_stays_switched_off_for_the_whole_run` (`ALLOW_MODEL_REQUESTS is False`, whole run completes); no module in this slice imports `pydantic_ai`.

**Failure cases covered:** every owner-router rejection separately (forwarded, quoted, edited, deleted, replay, bare confirmation, leading/trailing/multi-line text, lookalike handles, contact on the control chat, owner in another chat, malformed hash/nonce); rollback of close plus job (both close paths and window creation); duplicate admission; owner isolation; naive timestamp, unknown zone, malformed or missing fixture file; newer-schema database refused by `pa fixture run`; paused connection job not processed. Not covered: a crash between admission and job completion beyond the idempotent re-admission test (`test_processing_the_same_event_again_does_not_admit_it_twice`); invalidating pending effects on edit/delete (out of scope).

**Limitations, assumptions, open questions:** see decisions above, notably the tick-before-admit expectation and the missing `lease_next` kind filter. The replay set is in memory only, so a replay across a restart is not detected (durable protection is D6). Owner commands are recognised but not executed in this slice. The first commit attempt was blocked by detect-secrets on a test variable named `secret`; it was renamed, `.secrets.baseline` was not touched.

## Review

- Verdict (slice-reviewer, ran all four checks and two fixture runs: 337 passed, identical
  output; ~60 adversarial router inputs): **approve**; one major finding to fix before S5.
- Owner router: no bypass found (BOM, zero-width, `\r`, `\u2028`, NBSP, fullwidth, Cyrillic,
  handle lookalikes, transport flags, replay ordering). Owner identity comes from config only.
- Findings and outcome:
  1. Major: intake's `lease_next` had no kind filter, so a pending window job older than a due
     event job was leased by intake and stranded → **fixed** by the orchestrator:
     `JobRepository.lease_next(..., kinds=...)`; intake leases only `triage_source_event`
     (`test_intake_never_leases_an_older_window_job_while_event_jobs_are_due`,
     `test_lease_next_can_be_limited_to_job_kinds`).
  2. `from_me` is ignored: once the assistant sends previews from the owner's own number, an
     echoed preview containing a runnable `/approve` line would be a valid command → **open for
     D6**: the router must reject echoes of assistant-sent message IDs (stored sent IDs, plan
     D3.2), not all `from_me` messages, because on a linked device the owner's own typing is
     also `from_me`. Previews should also not contain a pasteable command line.
  3. `/correct` text accepted control and format characters → **fixed** (Cc/Cf rejected).
  4. Lookalike regression cases missing → **added** to the parametrized router test.
- Orchestrator finding (brief error): acceptance item 10 said "two messages 3 minutes apart
  then 60 s quiet → one window", contradicting plan 24.3. The implementation therefore closed
  windows only on the tick, so after an idle period unrelated bursts merged. **Fixed**: admitting
  an event first closes the chat's window if its quiet or age deadline passed at the event's
  observation time (`test_a_message_after_a_quiet_minute_closes_the_earlier_window_even_without_a_tick`,
  `..._by_age_without_a_tick`). Consequence: `pa fixture run` replays live arrival, so the
  Christmas question (19:02) and reply (19:05) now form **two** windows and two triage jobs.
  The reply's window alone does not contain "Natal" — a design decision for S5 (Rodrigo).

## Integration (orchestrator)

- Merged on main (see `docs/delivery/status.md` for commits); checks on the integrated commit `b2528c1`: ruff and format clean, pyright 0 errors, pytest "441 passed, 1 skipped, 3 deselected". No model calls, so no `-m local_model` run.

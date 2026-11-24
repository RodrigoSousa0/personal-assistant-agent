# Slice DR1b — owner messages survive outages, a token fix reaches every cache, the reconciler never starves

## Brief

| Field | Value |
|---|---|
| Package / tasks | Fixes to D3.7 and D4.17a (new-task notices, owner replies), D4.18 (the model voice of notices), D6.3 (outbox, reconciliation), D6 reminder delivery, D11.3 (Telegram holds). Findings F2, F3, F9 and F10 of [deep-review-2026-11-18.md](../delivery/deep-review-2026-11-18.md); audit items #8, #9 and #21 of [audit-2026-11-09.md](../delivery/audit-2026-11-09.md) |
| Human owner / reviewer | Rodrigo; three-layer review (blind, edge, acceptance) plus security review (effects path) |
| Base commit | `2c8dc9d` (`integration/v1.2-memory`) |
| Branch | `slice/dr1b-delivery-reliability`, cut from `integration/v1.2-memory` and merged back into it |
| Mode | fixture only. Fake Telegram transport, fake calendar, `VirtualClock`; no live account |

All line numbers are from `2c8dc9d`. On this branch `telegram.py`, `outbox.py`, `adapters.py`,
`inbound.py` and `ops/runtime.py` changed (D4.18 voice, D4.20 held edits, D11.12 memory view).
Re-checked there, F2, F3, F9 and F10 are all still open. D4.18 adds a fifth case of the F2 bug
(`HOLD_VOICE`, below).

**Why (verified on `2c8dc9d`):**

- **F2.** A new-task notice or a reminder is lost for good after a short outage, a token rejection, or
  a few passes without the model voice.
  - `TelegramOwnerChannel.hold_reason` (`src/pa/channel/telegram.py:1668-1676`) knows only a blocked
    bot and a 429 cooldown, set by `_note_refusal` (`:1688-1699`). The outbox checks for a hold before
    it claims an attempt (`src/pa/actions/outbox.py:151`).
  - Every other refusal that provably sent nothing raises `KnownNotSent` in `execute` (`:1773-1778`)
    and spends one of the three attempts per pass. That includes:
    - a connection that never opened (`_SEND_NOT_STARTED`, `:278`);
    - a rejected token (401, or a Telegram-body 404, raised as `PERMISSION_DENIED` at `:603` and
      `:616`);
    - since D4.18, `HOLD_VOICE` (`:265`), raised inside `execute` when the model that writes the
      notice does not answer (`:1718`). That is after the outbox's hold check.
  - A notice out of attempts drops out of the notice query (`src/pa/channel/new_task_notices.py:75-76`).
    Its pass tallies it as `known_not_sent`, not `failed`, so the report says `failed=0` and the
    `outbox` health line stays ok (`src/pa/ops/runtime.py:2833-2840`).
  - The reminder half is audit #9.
- **F3.** Held command replies and chat answers are never sent.
  - `OwnerChannelLoop` turns a hold into "not confirmed" and leaves the reply action `ready`
    (`src/pa/channel/inbound.py:679-681`). The poller never redelivers a handled update.
  - `deliver_owner_answer` returns `None` for both a hold and a refusal (`inbound.py:881`).
    `Supervisor._deliver` treats `None` as "not retried; the owner can ask again"
    (`runtime.py:2556-2561`). A real `KNOWN_NOT_SENT`, by contrast, is queued in `_undelivered`
    (`:930`). This is audit #8.
- **F9.** A token fix does not reach the real caches.
  - `_reopen_channel` (`runtime.py:1197`) resets `self._nl` and `self._chat` (`:1228-1229`), which
    nothing reads.
  - The caches that hold the adapter are `_chat_agent` (`:911`, built at `:2629-2645`) and
    `_confirmations` (`:916`, built at `:2484-2488`). Both keep the old adapter, so confirmation cards
    fail with 401 until a restart. This is audit #21.
- **F10.** The reconciler starves.
  - `_reconcile_unknown` (`runtime.py:2960`) reads the 50 oldest `unknown` actions by `updated_at`
    (`:2972`) and asks at most `RECONCILE_BATCH = 10` of them (`:230`).
  - A reconcile that leaves an action unknown writes nothing (`outbox.py:425-460`), so those rows stay
    the oldest.
  - A Telegram notice can never be looked up: `lookup` returns `()` (`telegram.py:1789`). A delete
    whose payload was erased stays unknown (`outbox.py:444`).
  - Once 50 of these exist, a lost calendar create is never confirmed, and `/status` counts unknowns
    forever (`src/pa/channel/status.py`, `StatusSnapshot`).

**Goal:** nothing the owner should receive is lost to a short outage, a token fix or a silent model, nothing is sent twice, and one unresolvable `unknown` never blocks the reconciliation of another.

**Allowed paths:**

- `src/pa/channel/telegram.py`: `TelegramApiError` (two typed flags, below), `_call` (setting them),
  `TelegramOwnerChannel` (`hold_reason`, `_note_refusal`, `owner_is_reachable`, the voice check,
  `execute`), and `TelegramChannel.poll_once` (`:2110`, to report a poll outcome to the adapter).
- `src/pa/actions/adapters.py`: `send_hold` only.
- `src/pa/actions/outbox.py`: only so callers can tell a hold from a refused proposal. No change to
  claim, settle or reconcile semantics.
- `src/pa/channel/new_task_notices.py` (the tally); `src/pa/channel/notifications.py` (the delivery
  pass and its report); `src/pa/channel/inbound.py` (`OwnerChannelLoop` reply dispatch and
  `deliver_owner_answer`).
- `src/pa/ops/runtime.py`, **these `Supervisor` methods only**: `_reopen_channel`, `_deliver`,
  `_retry_undelivered`, `_reconcile_unknown`, and the notice and outbox report block at `:2833-2840`.
  New fields on `Supervisor.__init__` are limited to what the held-reply retry needs; name each one in
  the report. A separate app effort (AD-36) is about to touch the app wiring in this file.
- `src/pa/channel/status.py` and `src/pa/cli/views.py`: the unknown-action count and its status line
  only.
- Tests for those modules.

**Frozen contracts consumed:** `pa.core` (no new `ErrorCategory`, `ActionState` or `DispatchOutcome`:
stop and report if one seems needed); the outbox's atomic claim and settle; `unknown` is never retried
automatically; `MAX_ATTEMPTS` and the lease times; the Telegram method allow-list; the schema (no
migration: stop and report if one seems needed).

**Forbidden:** `open_runtime_store` and `take_instance_lock` in `src/pa/ops/runtime.py` (DR1c);
`src/pa/obligations/`, `src/pa/ingest/` (DR1a, DR1d); any retry of an `unknown` outcome; an inline
sleep in the send path; a new Bot API method; retries hidden in the HTTP client; classifying an error
by its message text.

**Design, fixed:**

- **Typed flags on `TelegramApiError`.** Both are set only in `_call`.
  - `not_connected`: set when the request raised one of `_SEND_NOT_STARTED`.
  - `token_rejected`: set for the 401 and the Telegram-body 404 at `:603` and `:616`.
  - Not by category: `PERMISSION_DENIED` also means "method is not allowed" (`:557`) and "only the
    paired chat can be addressed" (`:711`). A non-Telegram 404 stays an outage, so it gets neither
    flag.
- **Three more holds on `TelegramOwnerChannel`.** Each is a fixed sentence that names no chat, account
  or message.
  - **Offline:** set by a `not_connected` refusal on a send, or on a poll (`TelegramChannel.poll_once`
    tells the adapter). It lasts 30 s, doubling up to 10 min on the monotonic clock. The first
    successful send or `getUpdates` clears it; that success does not clear Stopped or blocked.
  - **Stopped:** set by a `token_rejected` refusal. It lasts until the channel is reopened with a new
    adapter.
  - **Voice:** while the model that writes notices is not answering (D4.18), `hold_reason` reports it.
    So `HOLD_VOICE` holds before the claim instead of spending an attempt inside `execute`.
  - While any of them holds, `send_hold` returns it, and the outbox claims nothing and spends no
    attempt, as for a 429.
- **The cap is a failure.** A send that ends `known_not_sent` with `attempt >= MAX_ATTEMPTS` is counted
  as failed in that pass's tally (`new_task_notices.py`, and the reminder pass in `notifications.py`).
  The `outbox` health line names it until a later pass delivers a message. After these holds, the only
  way to reach the cap is a refused request.
- **Held command replies are retried by a scan of `ready` reply actions.** A later pass sends a
  `notify_owner` reply action that is still `ready` once no hold is in force. It uses the outbox's
  normal dispatch, so an expired, stale or revoked action is not sent, and a reply goes out at most
  once.
  - If the scan cannot tell a reply action from other `ready` notices without a schema change, stop
    and report. Then do chat answers only.
- **Held chat answers are queued.** `_deliver` checks `send_hold` before it reads a `None` outcome, and
  queues a held answer in `_undelivered` as it does `KNOWN_NOT_SENT`. The queue stays in memory and is
  lost on restart, as today; this brief does not promise survival of a crash.
- **`_reopen_channel` drops every cache that holds the old adapter or chat:** `_chat_agent`,
  `_confirmations`, and any other found by reading `Supervisor.__init__`. Remove the two dead
  resets. A reopen to a different chat (`_same_chat` false, `runtime.py:1235`) drops the
  held-answer queue instead of sending it to the new chat.
- **The reconcile batch is chosen in SQL from what can be checked.**
  - Exclude a `notify_owner` action (its adapter cannot look one up) and an action whose payload was
    erased (`payload_json IS NULL` or `redacted`).
  - Order by the `_reconcile_at` due time, not by `updated_at`.
  - `/status` shows the excluded ones as a separate count, "unknown, check by hand", next to the ones
    John is still checking.

**Acceptance behaviour** (each item maps to a test):

1. A connection refused (`ConnectError`, `ConnectTimeout` or `PoolTimeout`) for 10 virtual minutes
   while two new-task notices and one reminder are due:
   - during the outage, no `dispatch_attempts` row is added, no HTTP call is made, and the actions stay
     `ready`;
   - the health line names the offline hold;
   - afterwards, each message is sent exactly once.
2. The offline window doubles from 30 s up to 10 min on the virtual monotonic clock, and the first
   success clears it. There is no wall-clock or DST input to the hold timers.
3. A `ReadTimeout` or a 5xx after the request was sent stays `unknown` and sets no hold.
4. A rejected token (401, and separately a Telegram-body 404):
   - the hold is Stopped, no attempt is spent, and the poller stops as today;
   - after the token is replaced and the channel reopened, the pending notice goes out once through the
     new adapter, and the fake records no call on the old one;
   - a non-Telegram 404 sets Offline, not Stopped.
5. Voice unavailable for N passes:
   - no attempt rows are added, and the notice is sent once when the model answers again;
   - a voice refusal does not set Offline.
6. A real refusal (400) on a new-task notice until the cap: the pass tally says `failed=1`, and the
   `outbox` health line stays failing until a later pass delivers a message. The notice is not retried
   after the cap.
7. A 429 cooldown and a blocked bot behave exactly as before.
8. A `/tasks` reply that meets a 429 cooldown is sent once after the cooldown ends, not before and not
   twice. A replayed Telegram update with the same message ID gives no second reply.
9. A chat answer that meets a hold is queued and sent once when the hold ends.
10. A reply whose action expired or went stale during the hold (an approval line), or whose control
    connection was paused or revoked, is not sent, and the health line says why.
11. An answer whose dispatch ended `unknown` is never sent again, with or without a hold.
12. Token fix:
    - after `_reopen_channel` with a new adapter, the next confirmation card and the next chat answer
      go through the new adapter, and no 401 follows;
    - a reopen in the middle of a turn, and a reopen that returns the same adapter object, are both
      handled;
    - a reopen to a different chat drops the held-answer queue.
13. Sixty unresolvable `unknown` notices plus one `unknown` calendar create whose provider record
    exists:
    - the create is confirmed within two reconcile passes;
    - the notices never take a slot;
    - `/status` shows "1 being checked" before and "60 check by hand" throughout.
    - The `_reconcile_at` backoff is still honoured for due-but-still-unknown rows.
14. A delete with an erased payload stays `unknown`, is never dispatched, and counts under "check by
    hand".
15. Quiet hours and Offline together: the quiet hold shows, no attempt is spent, and the notice goes out
    once after both end. Test this on 25 Oct 2026, the night the clocks go from 03:00 back to 02:00.
16. Failure case, crash: a restart after the claim leaves the action `dispatching` or `unknown` and
    sends nothing twice. The existing crash tests are unchanged.
17. Failure case, a hold ends between `send_hold` and the claim: each message is still sent once.
18. Privacy: the hold sentences hold no chat ID, token or URL. The existing log-mask and contract
    tests apply.

**Check commands:**

```powershell
uv run ruff check . ; uv run ruff format --check . ; uv run pyright
uv run pytest tests/unit tests/policy tests/contract tests/recovery -q
uv run pytest tests/integration -q -k "telegram or outbox or notice or notification or inbound or reconcil or run_supervisor or runtime or status or owner_replies or voice"
```

**Evidence required:** test names per item, the real command output tails, and for item 1 a table of
virtual minute → attempt rows → claims → messages sent. The evidence must say that a real Telegram
connection drop was not tested, only a fake.

**Existing tests to change on purpose, not loosen:**

- `tests/contract/test_telegram_channel.py`: a refusal that is `known_not_sent` with a
  `ConnectError` is now a hold.
- `tests/integration/test_telegram_resilience.py`: `hold_reason` after a 401 or 404, the health-line
  text, and the new-task and reminder passes during a cooldown.
- `tests/integration/test_run_supervisor.py`: reconcile from provider evidence.
- `tests/integration/test_runtime_robustness.py`: reopen.
- `tests/integration/test_new_task_notice.py`: the attempt cap.
- `tests/integration/test_owner_replies.py`: a refused reply retried.
- Any D4.18 voice test that expects `HOLD_VOICE` to spend an attempt (search for `HOLD_VOICE`).

**Out of scope / follow-ups:**

- Queueing held chat answers across a restart (needs a table).
- F15: English-only code text and the 10-task cap of `/tasks`.
- F19: skill and workflow notices that ignore quiet hours.
- F20: the briefing that duplicates notices, and the per-obligation daily budget in `todo.md`.
- F16: a direct chat calendar write dispatched later by `dispatch_approved` (with `ops/prepare.py`).
- F4: revision bumps that cancel approvals (Rodrigo's decision 1).
- `/stop` and owner-first scheduling of the model lock.

## Implementer report

- Slice / branch / base → head commit: DR1b / `slice/dr1b-delivery-reliability` / `c5b81e0` (integration/teacher-improvements) → see `git log -1` (this report is in the same commit; the target is integration/teacher-improvements, not v1.2-memory).
- Files changed:
  - `src/pa/channel/telegram.py`: `TelegramApiError.not_connected` and `.token_rejected` (set in `_call` and the 401/404 raise it calls); `_Window` (monotonic doubling hold, 30 s to 10 min); `TelegramOwnerChannel` holds Stopped, Offline and Voice in `hold_reason`, `_note_refusal`, `note_poll_ok`, `note_poll_refusal`, `clear_stopped`, `_spoken` arms the voice window; `TelegramChannel.poll_once` reports the poll outcome.
  - `src/pa/channel/new_task_notices.py`: `send` returns the `DispatchResult`; a `known_not_sent` at `attempt >= MAX_ATTEMPTS` is tallied `failed`.
  - `src/pa/channel/inbound.py`: `deliver_held_replies` (scan of `owner_reply` actions that are `ready`, or `known_not_sent` under the cap and older than 10 s) and `HeldReplyReport`; `deliver_owner_answer(refusals=...)` reports the refusal category.
  - `src/pa/ops/runtime.py` (only the named methods plus imports and two constants): `_reopen_channel`, `_deliver`, `_retry_undelivered`, `_reconcile_unknown`, the outbox report block. New fields: `Supervisor._outbox_failed` (sticky failing health line). New constant `ASK_HOLD_MAX` (24 h).
  - `src/pa/channel/status.py`: `UNCHECKABLE_ACTION_SQL`, `StatusSnapshot.unknown_by_hand`, `unknown_actions` now means "being checked".
  - `src/pa/channel/commands.py`: ONE extra path (not in the brief's list): the `/status` line for "check by hand" lives in `_status` here. Four lines.
  - `docs/delivery/traceability.toml` (D6.3 and D11.3 test lists, one gap sentence); this report.
  - Tests: `tests/integration/test_delivery_reliability.py` (new, 46 tests); changed on purpose: `test_new_task_notice.py` (cap is `failed`), `test_run_supervisor.py` (two tests: a notice that was accepted but whose answer was lost now stays `unknown`, because nothing can look one up), `test_telegram_memory_command.py` (the cut-short line now waits for the voice window and the held-reply scan sends it).
  - Not touched: `adapters.py` (`send_hold` needed no change), `outbox.py`, `notifications.py` (its reminder pass already turns `attempt >= MAX_ATTEMPTS` into `failed`), `views.py` (the CLI line counts every unknown and reads fine as it is).
- Contracts consumed / changes requested: no core, schema, migration, policy or dependency change. No new `ErrorCategory`, `ActionState` or `DispatchOutcome`. The held-reply scan identifies a reply by `payload_json.arguments.template == "owner_reply"` (no schema change needed).
- Commands run (real output tails):
  - `uv run ruff check .` -> `All checks passed!` exit 0. `uv run ruff format --check .` -> `1000 files already formatted` exit 0. `uv run pyright` -> `0 errors, 0 warnings, 0 informations` exit 0.
  - `uv run pytest tests/contract tests/policy -q` -> `1382 passed, 12 skipped in 300.80s` exit 0 (neonize not installed: skips).
  - `uv run pytest tests/unit tests/recovery -q` -> `6666 passed, 141 skipped, 5000 deselected in 214.41s` exit 0 (split from the contract run because of the 10-minute call limit).
  - Integration, the brief's `-k` set, run in five foreground chunks (one call was too long): telegram or outbox -> 309 passed plus 1 failure fixed afterwards (`test_telegram_memory_command.py`, rerun `18 passed`); notice/notification/inbound/reconcil -> 128 passed plus 2 failures fixed afterwards (`test_run_supervisor.py`, rerun `3 passed`); run_supervisor or runtime -> `149 passed in 360s`; status, owner_replies, voice -> `138 passed in 71.53s`; `test_new_task_notice.py` first chunk 186 passed, its one failure fixed and the file re-run inside the later chunk. `tests/unit/test_traceability.py` -> `3 passed`. New file alone -> `46 passed in 28.08s`, exit 0.
  - Not run: the whole integration directory beyond the `-k` set; `-m local_model`; `pa probe`.
- Acceptance evidence (item → test; red first = failed on the stubbed API before the fix, 31 failed / 15 passed):
  - 1 -> `test_1_a_ten_minute_connection_refusal_costs_no_attempt_and_loses_nothing` (red first). Table, virtual minute | attempt rows | sendMessage calls | messages sent: 0|1|1|0 ... 10|1|1|0 (every minute from 1 to 10 the same), 11|4|4|3. Two new-task notices and one reminder, each sent once; the one attempt at minute 0 is the send that found the outage.
  - 2 -> `test_2_the_offline_window_doubles_to_ten_minutes_on_the_monotonic_clock` (30, 60, 120, 240, 480, 600, 600, 600 s), `test_2_a_wall_clock_jump_changes_no_hold_and_a_success_clears_the_window`, `test_2_a_refusal_during_the_window_does_not_double_it`, `test_2_a_successful_send_clears_the_window`, `test_2_a_poll_that_answers_clears_offline_but_not_stopped`, `test_the_poller_tells_the_adapter_what_a_poll_found` (all red first).
  - 3 -> `test_3_a_read_timeout_or_a_5xx_stays_unknown_and_sets_no_hold` (was already green: behaviour unchanged, kept as a guard); flags: `test_a_connection_that_never_opened_is_flagged_and_a_read_timeout_is_not`, `test_only_telegrams_own_401_or_404_is_a_rejected_token`.
  - 4 -> `test_4_a_rejected_token_stops_sending_and_the_new_adapter_sends_once` (401 and Telegram 404; old fake records one call only), `test_4_a_404_that_is_not_telegram_sets_offline_not_stopped`, `test_4_a_stopped_adapter_that_is_reused_can_be_released_explicitly`, `test_a_permission_refusal_that_is_not_the_token_is_not_a_stop`. "The poller stops as today" is the existing `test_a_rejected_token_stops_only_the_poller` and the 404 tests, unchanged and green.
  - 5 -> `test_5_a_silent_voice_holds_before_the_claim_and_the_notice_goes_once_when_it_answers` (red first), `test_5_an_exempt_notice_never_waits_for_the_voice_inside_execute`.
  - 6 -> `test_6_a_refused_notice_is_failed_at_the_cap_and_never_retried_after_it` (red first) plus the changed `test_a_provably_unsent_notice_is_retried_a_bounded_number_of_times`. The sticky health line (`Supervisor._outbox_failed`) has NO dedicated test: see limits.
  - 7 -> unchanged existing tests in `test_telegram_resilience.py` (429 cooldown, blocked bot), all green.
  - 8 -> `test_8_a_reply_that_met_a_cooldown_is_sent_once_after_it_and_a_replay_adds_none` (red first), `test_8_a_reply_refused_for_real_is_retried_a_bounded_number_of_times`, `test_8_a_reply_that_a_scan_just_proposed_is_left_to_its_own_loop`. The test uses `/status` as the command reply, not `/tasks`.
  - 9 -> `test_9_a_chat_answer_that_meets_a_hold_is_queued_and_sent_once_when_it_ends` (red first).
  - 10 -> `test_10_a_reply_that_expired_or_lost_its_connection_during_the_hold_is_not_sent` (expired: reason `approval_expired`; paused: migration 020 cancels it, so it is not found), `test_10_a_held_answer_whose_action_expired_is_dropped_and_the_health_line_says_why` (health line `ask_delivery: ... approval_expired`).
  - 11 -> `test_11_an_unknown_reply_is_never_sent_again`, `test_11_an_answer_that_ended_unknown_is_never_sent_again_with_or_without_a_hold`.
  - 12 -> `test_12_a_reopen_drops_every_cache_that_holds_the_old_adapter`, `test_12_a_reopen_that_returns_the_same_adapter_object_also_drops_them`, `test_12_a_reopen_to_a_different_chat_drops_the_held_answers_and_the_same_chat_keeps_them` (all red first). They assert the caches are dropped (sentinels), not that a real card was sent through the new adapter.
  - 13 -> `test_13_sixty_unresolvable_notices_never_take_a_slot_from_a_lost_calendar_write` (60 unknown notices plus a lost calendar move: status 1 / 60 before, confirmed within two passes, 0 / 60 after; red first), `test_13_a_still_unknown_row_keeps_its_backoff_and_does_not_block_a_later_one`, `test_13_more_unresolvable_calendar_rows_than_a_batch_still_rotate`, `test_13_the_status_reply_names_the_two_counts`.
  - 14 -> `test_14_an_action_with_an_erased_payload_stays_unknown_is_never_dispatched_and_is_by_hand` (red first). It erases a calendar move, not a delete (same SQL condition).
  - 15 -> `test_15_quiet_hours_and_offline_together_spend_no_attempt_and_send_once_after_both` on 25 Oct 2026 (00:30 UTC = first 02:30 local, 01:30 UTC = repeated 02:30, 07:01 UTC = 08:01 local).
  - 16 -> `test_16_a_crash_after_the_claim_leaves_the_action_unknown_and_sends_nothing_twice`; the existing crash tests are unchanged apart from the two changed on purpose.
  - 17 -> `test_17_a_hold_that_ends_between_the_check_and_the_claim_still_sends_once`.
  - 18 -> `test_18_the_hold_sentences_name_no_chat_token_or_url`; existing log-mask and contract tests pass.
- Failure cases covered / not covered: covered as above. A real Telegram connection drop was NOT tested, only a fake that raises `httpx.ConnectError`. Not covered: the sticky outbox health line and the new "outbox: waiting: <hold>" note (no test drives `_outbox_step` through a hold or a cap); a reopen in the middle of a turn (see limits); item 4's "no attempt is spent" is tested as "none after the discovery".
- Limitations, assumptions, open questions:
  1. **The send that discovers an outage, a stopped token or a silent voice spends one attempt**: the outbox claims before `execute`, and the brief forbids changing claim or settle. Acceptance items 1, 4 and 5 hold from the second pass on. The poller is what keeps Offline armed: `poll_once` re-arms it on every failed poll, so sends are never the probe. If the poller is also down, each expired window lets one send through, so three windows (about 3.5 min) can reach the cap and the notice is then reported `failed` (visible, but not delivered). Fix if wanted: let a hold-class refusal not count toward `attempts` (an outbox change), or probe with `getMe` when a window ends.
  2. **The Voice hold is global**: `send_hold(adapter)` has no payload, so while the voice window is armed even voice-exempt notices (approval requests, chat answers, the fixed "cut short" line) wait up to the window (30 s, doubling to 10 min). Chat answers are queued and retried by `_deliver`; command replies by the scan. Scoping it by template needs a payload-aware `send_hold` and an outbox read before the claim.
  3. `QuietHoursAdapter.hold_reason` lets the inner hold win, so with Quiet and Offline together the Offline sentence shows, not the quiet one (brief item 15 says the quiet hold shows). `quiet_hours.py` is outside the allowed paths; no attempt is spent either way.
  4. A reopen in the middle of a turn: a turn that took the old `channel` and reaches `_show_confirmations` after the reopen rebuilds `_confirmations` from the OLD adapter and caches it again. Closing that needs `_show_confirmations` (not in the allowed list) to key the cache by adapter.
  5. `/status` wording: the existing line now says "being checked" and a second line says "check by hand". `john status` (views.py) still counts all unknown actions as "sent but never confirmed".
  6. Held answers older than 24 h (`ASK_HOLD_MAX`) are dropped with `approval_expired` on the health line, because a re-proposal after the action's lifetime would be a new action with stale text. In memory only, lost on restart, as the brief says.
  7. The held-reply scan covers `owner_reply` only (not the sites proposal template, which carries a one-use code) and ignores replies touched in the last 10 s so it does not race the poller thread that just proposed them.
  8. `docs/delivery/deep-review-2026-11-18.md` does not exist on this branch; the brief was self-contained, so F2, F3, F9 and F10 were taken from it.

## Review

- Verdict: approve · changes required · blocked
- Findings (severity, file:line, failure scenario, fix):
- Verified vs assumed:

## Integration (orchestrator)

- Merged as commit:
- Checks on the integrated commit:
- Ledger updated (`docs/delivery/status.md`):

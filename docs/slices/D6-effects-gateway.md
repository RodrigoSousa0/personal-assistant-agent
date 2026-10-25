# Slice D6 — minimal effects gateway, owner notice and echo suppression (implemented for Andrei's review)

Read `docs/slices/CLOUD-SESSION-ENV.md` first: no local test runs are possible; CI is the gate.

## Brief

| Field | Value |
|---|---|
| Package / tasks | D6.1–D6.5 minimal (backlog D6), D3.2/D3.5 follow-ups (durable replay store, sent-ID echo suppression); plan sections 6, 8 (plan change), 9, 16 (owner copy), 20, 24.2, 24.7 (refusal/causation), 24.8 (logical effect identity, retry layers, schema/capability upgrade); architecture AD-8–AD-11, H-2, H-5, H-11, H-15 |
| Human owner / reviewer | **Andrei** (accountable owner and reviewer; implemented for his review under Rodrigo's WHOLE_PROJECT scope), policy review: both |
| Base commit | branch head when the worktree is created (contract v1.5, migration 011, `pa/actions/policy.py`) |
| Branch | `slice/d6-effects-gateway` |
| Mode | fixture only — fake adapters, no provider, no account, no network |

**Goal:** a typed proposal with canonical payload hash goes through exact one-use owner
approval (or the automatic fixed-owner notice rule), an atomic dispatch claim, a fake adapter and
a receipt, with `confirmed` / `known_not_sent` / `unknown` outcomes; due reminders reach a fake
owner channel; the assistant's own sent messages are recognised by stored IDs.

**Allowed paths:** new `src/pa/actions/{proposals,approvals,outbox,receipts,adapters}.py`,
`src/pa/channel/owner_router.py` (add durable store + echo classification; keep every existing
behaviour and test), new `src/pa/channel/{previews,notifications,commands}.py`, new tests in
`tests/policy/`, `tests/recovery/` (create the folder with an empty `__init__.py` only if the
other test folders have one — check), `tests/integration/`, `tests/unit/`.

**Frozen contracts consumed (do not edit):** `pa.core.models` v1.5 (`ActionPayload`,
`ActionProposal`, `logical_effect_key`, `ApprovalDecision`, `ApprovalReceipt`,
`DispatchResult`, `ActionReceipt`, `ActionState`, `CapabilityId`, `OwnerCommand`, …),
`pa.core.canonical.payload_hash`, migration 011 (tables `actions`, `approval_decisions`,
`dispatch_attempts`, `action_receipts`, `rejection_controls`, `owner_command_receipts`,
`sent_messages`; trigger `erase_action_payloads`), `pa.actions.policy` (`CAPABILITIES`,
`spec_for`, `POLICY_REVISION`, `APPROVAL_LIFETIME`), `JobRepository.lease_next/complete`,
`ObligationRepository.get`, `InboundMessage`, `OwnerRouter`, `TrustedContext`.
A contract change you need → stop and report; do not edit core, SQL or policy.

**Forbidden:** schema/core/policy edits, new dependencies, any real provider or network call,
a generic send/HTTP tool, a model-chosen recipient, model calls, payment anything, hidden
retries, auto-retry of `unknown`.

### Design decisions (orchestrator, fixed)

1. **Proposals** (`actions/proposals.py`): `ActionService.propose(ctx, payload, *, intent_key,
   evidence=(), now) -> ProposedAction` where `ProposedAction` is a frozen dataclass
   `(proposal: ActionProposal, state: ActionState, nonce: str | None, linked: bool)`.
   Code computes `payload_hash`, `logical_effect_key(payload, intent_key)`, the preview (rendered
   by `channel/previews.py` from the payload only) and `expires_at = now + spec.lifetime`.
   Checks, all in one writer transaction: `payload.owner_id == ctx.owner_id`;
   `spec_for(payload.capability)` exists; capability/payload-schema versions and
   `policy_revision` equal the registry/`POLICY_REVISION`; argument keys exactly
   `spec.arguments`; if pinned, the obligation exists for this owner, is open (not closed or
   cancelled) and its revision equals `payload.obligation_revision`; a `rejection_controls` row
   for the same `(logical_effect_key, payload_hash)` with `until IS NULL OR until > now` →
   `permission_denied`. **Idempotency:** if an action with the same `(logical_effect_key,
   effect_occurrence=1)` already exists in `proposed`/`awaiting_approval`/`ready`/`dispatching`/
   `unknown`/`confirmed`/`known_not_sent` and the same `payload_hash`, return it with
   `linked=True` (no new row, no new nonce returned). Same key, different hash, while the other
   is reserved → `ambiguous` (conflicting payloads need resolution). `AUTOMATIC` capabilities
   are stored directly as `ready` (reserving the effect); `OWNER_APPROVAL` ones as
   `awaiting_approval` with a fresh `secrets.token_urlsafe(18)` nonce, stored only as
   `payload_hash(nonce)`-style SHA-256 (`"sha256:" + sha256(nonce.encode()).hexdigest()`), the
   clear nonce returned once in `ProposedAction.nonce` for the preview.
2. **Approvals** (`actions/approvals.py`): `ApprovalService.record(ctx, decision:
   ApprovalDecision, now) -> ApprovalReceipt`. Requires `ctx.channel` to be `OWNER_CHAT` or
   `CLI`/`FIXTURE` with `decision.owner_id == ctx.owner_id`. One writer transaction: action must
   exist for this owner (else `invalid_input`, same message for foreign/missing) and be
   `awaiting_approval` (else `permission_denied` "already decided or not awaiting approval");
   `now >= expires_at` → mark `expired`, commit, raise `approval_expired`; an existing
   `approval_decisions` row → `permission_denied` (one-use). APPROVE: `payload_hash` must equal
   the stored hash and the nonce hash must match (`hmac.compare_digest`), else
   `permission_denied` without consuming; the pinned obligation revision must still be current
   and open, else `stale_revision` and the action becomes `cancelled`; policy revision must equal
   `POLICY_REVISION`, else `approval_expired` (incompatible upgrade expires consent, plan 24.8).
   Then insert the decision and move to `ready` **in the same transaction**; if the partial unique
   reservation fails (`sqlite3.IntegrityError`) because an equivalent intent is already reserved,
   mark this action `cancelled` and raise `ambiguous` naming no content. DENY: insert decision,
   state `denied`, insert `rejection_controls(until NULL)`. `commands.py` maps an `OwnerCommand`
   of kind APPROVE/DENY to `ApprovalDecision.from_command` and this service; other kinds keep the
   router's current "recognised, not executed" behaviour (out of scope).
3. **Outbox** (`actions/outbox.py`): `Outbox.dispatch(ctx, action_id, adapter, now) ->
   DispatchResult`. Claim transaction: action `ready`, not redacted, `now < expires_at` (else
   `expired` + `approval_expired`), pinned obligation still at the payload revision and open (else
   `cancelled` + `stale_revision` — the stale reminder is suppressed here), capability spec still
   matches the stored versions/policy (else `expired` + `approval_expired`); insert
   `dispatch_attempts(attempt = attempts + 1, claim_token = new random, outcome NULL)`, set
   `attempts`, state `dispatching`. **Then, outside any transaction,** call the adapter with the
   payload and `correlation = action_id`. Result transaction: write the attempt outcome and the
   action state from the adapter result; on `confirmed`, insert the receipt
   (`receipts.py` verifier) and, for owner notices, a `sent_messages` row with the adapter's
   provider message ID. Adapter exceptions map: a typed `KnownNotSent` → `known_not_sent`;
   anything else (timeout, crash after accept, unexpected error) → `unknown`
   (`unknown_after_dispatch`). `Outbox.retry_known_not_sent(ctx, action_id, adapter, now)` is
   allowed only when `spec.retry_known_not_sent`; it re-runs every claim check and creates a new
   attempt of the same intent; for calendar moves it raises `stale_revision` (a new proposal is
   required). `Outbox.recover_in_flight(ctx, now) -> int` (startup only, under exclusive
   admission — say so in the docstring): every attempt with `outcome IS NULL` becomes `unknown`
   and its action `unknown`. `Outbox.reconcile(ctx, action_id, adapter, now)`: for `unknown`
   only; `adapter.lookup(correlation)` returning exactly one record whose content hash matches
   the payload → `confirmed` + receipt (+ sent row); zero or several → stays `unknown` (never
   turned into `known_not_sent`, plan 24.2). Nothing ever re-dispatches an `unknown` action.
4. **Adapters** (`actions/adapters.py`): `EffectAdapter` protocol
   (`execute(payload, correlation) -> AdapterAck`, `lookup(correlation) -> tuple[AdapterAck,
   ...]`), `AdapterAck(provider_reference, content_hash, observed_at)`, `KnownNotSent`
   exception. `FakeOwnerChannel(connection_id, chat_id, clock)` keeps an in-memory provider
   log, returns provider message IDs, exposes `inbound_echoes() -> list[InboundMessage]`
   (the provider echo of each sent message: same connection/chat/provider ID, `from_me=True`,
   sender = the owner's handle) and failure modes `refuse_next()` (raises `KnownNotSent`, nothing
   logged), `crash_after_accept_next()` (logs the message, then raises `RuntimeError`),
   `timeout_next()` (raises `TimeoutError`, nothing logged). `FakeCalendar(clock)` holds events
   `{event_id: (start, end, etag)}`; `execute` for `calendar_move_event` requires `etag` to match
   (mismatch → `KnownNotSent` with a stale marker so the outbox raises `stale_revision`), moves the
   event, bumps the ETag; `readback(event_id)`; `lookup` by correlation. Adapters receive only the
   typed payload; they choose no recipient and no URL.
5. **Receipts** (`actions/receipts.py`): `verify(payload, ack, adapter) -> ActionReceipt` per
   `spec.verifier`: owner notice → phase `accepted`, origin `action_caused`; calendar move →
   read back the event, require start/end equal to the payload, phase `domain_completed`, else
   raise `verifier_failed` (the action stays `confirmed` with no domain receipt; the obligation is
   not touched). A receipt never closes an obligation in this slice.
6. **Reminder delivery** (`channel/notifications.py`): `deliver_due_reminders(ctx, store,
   adapter, clock, worker_id) -> ReminderReport` leases `OBLIGATION_REMINDER` jobs only
   (`kinds={JobKind.OBLIGATION_REMINDER}`), and for each: if the obligation is missing, not
   `active`, or its revision differs from `job.obligation_revision` → complete the job
   `succeeded` and count it as `suppressed_stale` (no action); otherwise propose a
   `notify_owner` payload (target = the configured owner channel ID, template `reminder`, text
   rendered by `previews.py` in Europe/Brussels with plan 16 copy — e.g. "Possible task — dates
   unclear: …" for an uncertain window, never invented dates) with
   `intent_key = "reminder:" + job.dedupe_key`, dispatch, then complete the job. A crash between
   propose and dispatch re-leases the job later; propose links to the same action (idempotent)
   and dispatch continues only if it is still `ready`; an `unknown` one is reported, not resent.
7. **Durable replay + echo suppression** (`channel/owner_router.py`): add
   `DurableSeenMessages(store, owner_id, clock)` implementing `SeenMessageStore.add_if_new`
   with `INSERT OR IGNORE INTO owner_command_receipts` in its own writer transaction
   (rowcount 1 → True). Add `SentMessageLookup` protocol + `StoredSentMessages(store,
   owner_id)` reading `sent_messages`, an `AssistantEcho(message, action_id)` result, and an
   optional `sent` constructor argument on `OwnerRouter`. In `route`, **before** the owner/command
   checks and the replay store, a message whose `(connection_id, chat_id, provider_message_id)`
   is a stored sent message is returned as `AssistantEcho` — never a command, never source
   content. `from_me` is not consulted (the owner's own typing is `from_me` too). Keep
   `InMemorySeenMessages` for existing tests.

### Acceptance behaviour (each item maps to at least one test; plan §9/§14 failure cases)

1. Changed payload hash, wrong nonce, reused decision, expired approval, wrong owner, stale
   obligation revision and changed policy revision are all denied with their typed category, and
   none consumes the approval or dispatches (backlog D6 acceptance).
2. Two separately proposed actions for the same logical effect with the same payload: the
   second propose links (`linked=True`); with an injected second row (different action IDs,
   both approved), exactly one reaches `ready`/one dispatch claim (plan 24.8).
3. Crash before provider call (claim committed, adapter never called, process "dies"):
   `recover_in_flight` → `unknown`; no second dispatch happens on restart.
4. Provider accepted then crash (`crash_after_accept_next`): outcome `unknown`; `dispatch` again
   is refused; `reconcile` finds exactly one provider record → `confirmed` + receipt + sent row.
5. `refuse_next` → `known_not_sent`; `retry_known_not_sent` creates attempt 2 of the **same**
   action (no new action, no new consent) and confirms; calendar `known_not_sent` (stale ETag)
   cannot be retried → `stale_revision`.
6. `timeout_next` → `unknown`, and `reconcile` with zero provider matches leaves it `unknown`.
7. Deny writes a rejection; re-proposing the same payload is `permission_denied`; a materially
   changed payload (different hash) can be proposed (plan 24.7: "denial → three irrelevant
   events" — show three re-propose attempts of the identical payload all denied).
8. Reminders: due reminder → exactly one owner notice with a receipt and a `sent_messages` row;
   running `deliver_due_reminders` twice sends nothing more; obligation cancelled or revised
   before the due time → `suppressed_stale`, no notice (backlog D6 "stale reminder suppressed").
9. Echo suppression: the fake channel's echo of a sent notice routes to `AssistantEcho`; the
   owner's own typed `/status` (also `from_me=True`, different provider ID) still routes as a
   command; a third party quoting the notice text is still source content.
10. Durable replay: the same owner command message handled through `DurableSeenMessages` on a
    reopened `Store` (restart) is rejected as already handled.
11. Erasure: erasing the source of an obligation with an `awaiting_approval` action cancels it
    and nulls its payload/preview; approving it afterwards fails; a `dispatching` one keeps its
    state (in-flight uncertainty stays visible).
12. Calendar move happy path: propose (awaiting approval) → approve with exact hash+nonce →
    dispatch → FakeCalendar moved, readback receipt `domain_completed`; the obligation state is
    unchanged (a receipt never closes it here).
13. Policy registry test (`tests/unit/test_action_policy.py`): every `CapabilityId` has a spec,
    `NEVER`/unregistered raises, owner notice is automatic with a fixed-destination effect class,
    calendar move requires approval and forbids known-not-sent retry.

**Evidence required:** test names per item; `ruff`/`py_compile` outputs; a short note of any
place where you were unsure of an existing helper's behaviour.

**Out of scope / follow-ups:** MCP action server (`mcp_servers/actions.py`), digest/quiet-hours
deferral beyond the existing 08:00 run time, Gmail/WhatsApp real adapters, multi-event changes,
owner `status/tasks/why` execution, bill allocation (D6.4 bill part), recovery generation (H-10).

## Implementer report

**Slice / branch / base:** D6 minimal effects gateway, owner notice and echo suppression;
`slice/d6-effects-gateway`; base `6a7ed85`. Nothing could be run locally (no pydantic, pytest or
uv in this container; see CLOUD-SESSION-ENV.md), so **no test has been executed**. What was run:
ruff check and format on the whole tree (clean), `python3.12 -m compileall src tests`
(clean), `migcheck.py` (migrations 001-012 apply), and a scratch script
(`d6check.py`, kept outside the repository) that replays every SQL statement the slice writes,
copied verbatim, against the real migrations in stdlib SQLite 3.45.1: both insert shapes, the
approval and denial writes, the `ON CONFLICT` refusal upsert, the reservation index firing on a
second `ready`, claim/outcome/receipt/sent-message writes under every CHECK, `recover_in_flight`,
`INSERT OR IGNORE` replay, the test-only SQL, and the erasure triggers. pyright found one real
typing error in `previews.py` (fixed); everything else is import noise because pydantic is
missing, so type checking of the new modules is effectively **not verified**.

**Files (source):** `src/pa/actions/{proposals,approvals,outbox,receipts,adapters}.py`,
`src/pa/channel/{previews,notifications,commands}.py`, `src/pa/channel/owner_router.py`
(`DurableSeenMessages`, `SentMessageLookup`, `StoredSentMessages`, `AssistantEcho`, optional
`sent` argument; existing behaviour untouched).
**Files (tests):** `tests/integration/d6_support.py` (shared world, not collected),
`tests/integration/test_gateway_{approvals,dispatch,reminders,owner_channel}.py`,
`tests/unit/{test_action_policy,test_effect_adapters,test_previews}.py`.

**Acceptance item to tests**

1. `test_gateway_approvals`: `test_a_changed_payload_hash_is_denied_and_does_not_consume_the_approval`,
   `test_a_wrong_nonce_is_denied_with_the_same_message_as_a_wrong_hash`,
   `test_a_reused_decision_is_denied_and_changes_nothing`,
   `test_an_expired_approval_is_refused_and_the_action_expires` (at exactly 10 and at 11 minutes),
   `test_a_decision_for_another_owner_is_denied_and_a_foreign_id_looks_missing`,
   `test_a_revised_obligation_makes_the_approval_stale_and_cancels_the_action`,
   `test_a_changed_policy_revision_expires_the_consent`; each asserts no decision row, no dispatch
   attempt and an empty provider log.
2. `test_the_same_proposal_twice_links_to_the_first_action_without_a_new_nonce`,
   `test_an_injected_second_row_for_one_effect_cannot_also_become_ready` (second approval is
   `ambiguous`, clone `cancelled`, one dispatch).
3. `test_gateway_dispatch::test_a_crash_after_the_claim_becomes_unknown_on_restart_and_is_never_redispatched`
   (reopens the database; `ProcessDied` is a `BaseException`).
4. `test_crash_after_accept_is_unknown_then_reconciled_from_exactly_one_provider_record`.
5. `test_a_refusal_is_known_not_sent_and_a_retry_is_a_second_attempt_of_the_same_action`,
   `test_a_stale_etag_is_known_not_sent_and_cannot_be_retried`.
6. `test_a_timeout_is_unknown_and_reconcile_with_no_provider_record_stays_unknown`, plus
   `test_several_matching_provider_records_stay_unknown`,
   `test_a_provider_record_with_other_content_does_not_confirm`.
7. `test_a_denial_is_remembered_and_three_identical_reproposals_are_all_refused`
   (and a changed payload is a new proposal), `test_a_snoozed_refusal_lapses_at_its_deadline`.
8. `test_gateway_reminders`: `test_a_due_reminder_is_sent_once_with_a_receipt_and_a_sent_message_id`,
   `test_running_the_delivery_again_sends_nothing_more`,
   `test_a_reminder_cancelled_with_its_obligation_before_it_is_due_sends_nothing`,
   `test_a_leased_reminder_whose_obligation_was_cancelled_meanwhile_is_suppressed`,
   `test_a_reminder_for_a_revision_that_has_moved_on_is_suppressed`; also crash between propose
   and dispatch, unknown never resent, known-not-sent retried, attempt limit.
9. `test_gateway_owner_channel`: `test_the_echo_of_a_sent_notice_is_an_assistant_echo_not_a_command_or_source`,
   `test_the_owners_own_typed_status_is_still_a_command_although_it_is_from_me`,
   `test_a_third_party_quoting_the_notice_text_is_source_content`.
10. `test_a_handled_command_is_rejected_after_a_restart`, `test_add_if_new_is_atomic_across_instances_and_rejects_unusable_keys`.
11. `test_gateway_approvals::test_erasing_the_source_cancels_an_awaiting_action_and_approval_then_fails`,
    `test_erasing_the_source_cancels_a_ready_action_so_it_cannot_dispatch`;
    `test_gateway_dispatch::test_erasing_the_source_while_dispatching_keeps_the_in_flight_state_visible`.
12. `test_an_approved_calendar_move_is_dispatched_read_back_and_receipted` (obligation unchanged),
    `test_a_failed_readback_is_reported_and_leaves_no_domain_receipt`.
13. `tests/unit/test_action_policy.py`.

**Decisions where the brief left room (please review)**

- Verifier failure after a provider accept: the action is committed `confirmed` with no receipt,
  then `dispatch` raises `verifier_failed`. Same for an owner-channel connection that is not
  registered (the sent-message row cannot be written, so echo suppression would silently fail;
  this is reported, not hidden).
- `reconcile` keeps the attempt row's recorded `unknown` outcome and attaches the provider
  reference beside it; the action becomes `confirmed`.
- A stale ETag is a normal `known_not_sent` dispatch result; `retry_known_not_sent` then raises
  `stale_revision` because the capability forbids retry.
- `known_not_sent` keeps the effect reservation while the action can still be retried. A refused
  retry (capability forbids it) now cancels the action in the same claim transaction, which
  releases the reservation, so the same payload can be proposed again (review round 1, item 3).
- Signature additions, all keyword/optional: `receipts.verify(..., *, action_id)` (the receipt needs
  it), `AdapterAck.connection_id/chat_id` (owner notices say where they went, which is how the
  outbox writes `sent_messages`), `FakeOwnerChannel(..., *, owner_handle=...)`,
  `deliver_due_reminders` takes the target chat from `adapter.chat_id`.
- `deliver_due_reminders` retries a `known_not_sent` notice on a later lease (job left leased) up
  to `MAX_ATTEMPTS = 3`, then fails the job. It never touches `unknown`.
- Stateful tests live in `tests/integration/` (a package with the shared `d6_support` module);
  `tests/policy` and `tests/recovery` have no `__init__.py`, and importing the shared module from
  them would depend on collection order, so they were not used.

**Not covered / out of scope as briefed:** MCP action server, digest/quiet hours, real adapters,
status/tasks/why execution, bill allocation, startup expiry sweep of stale approvals (plan 16).

**Doubts about existing helpers**

- `Writer.transaction()` has no savepoints; the approval conflict path relies on SQLite keeping the
  transaction usable after a failed `UPDATE` (true for the default ABORT resolution; checked in
  the scratch script).
- `JobRepository.lease_next` hands back a job whose lease expired, so a `known_not_sent` reminder
  is retried only after `LEASE_FOR` (5 minutes); tests advance the virtual clock 6 minutes.
- `INSERT OR IGNORE` also ignores CHECK failures, so `DurableSeenMessages` rejects keys over 512
  characters itself instead of reporting them as replays.
- `ObligationRepository.get` is a static method taking a connection; used as such.

### Review round 1 fixes (head after this round: see the commit log)

1. `previews._local` now appends the zone abbreviation (CEST/CET), so 00:30Z and 01:30Z on
   25 Oct 2026 no longer read alike; the move preview reads "A until B". Tests:
   `test_previews::test_the_repeated_hour_on_the_day_the_clocks_go_back_reads_differently`,
   `test_a_window_straddling_the_fold_reads_as_ending_after_it_starts`,
   `test_an_expiry_across_the_fold_reads_after_the_proposal_time`; expected constants updated.
2. `propose` first expires this effect's `awaiting_approval`/`ready` rows whose `expires_at <= now`,
   so an expired same-hash row is never linked. Tests (`test_gateway_approvals`):
   `test_an_expired_awaiting_proposal_is_replaced_by_a_fresh_one_not_linked`,
   `test_an_approved_but_undispatched_move_that_expired_is_replaced_not_linked`,
   `test_a_proposal_before_expiry_still_links`.
3. Refused retry cancels the action: `test_gateway_dispatch::test_a_refused_retry_releases_the_reservation_for_the_same_payload`
   (and the stale-ETag test asserts `cancelled`).
4. The claim requires `payload.target == adapter.chat_id` for owner notices (no attempt row
   otherwise): `test_a_notice_for_another_chat_than_the_adapters_is_refused_before_any_attempt`.
5. `_safe_verify` maps any verifier exception to `verifier_failed` after the accept, used by
   dispatch and reconcile: `test_a_verifier_that_raises_is_a_failed_check_and_the_send_stays_confirmed`.
6. `deliver_due_reminders` handles each job in isolation: a `PaError` is counted `failed`, the job is
   completed failed if still leased to this worker (a lost lease is ignored), the pass continues:
   `test_gateway_reminders::test_a_reminder_that_fails_is_counted_and_the_next_one_is_still_delivered`.
7. A linked proposal keeps the first row's evidence (documented in `_linked`, no merge):
   `test_a_linked_proposal_keeps_the_first_evidence_and_does_not_merge`.
8. `test_a_reminder_released_after_a_crash_is_unknown_after_recovery_and_not_resent`,
   `test_a_reminder_released_while_the_action_is_still_dispatching_is_not_resent`,
   `test_an_acknowledgement_without_a_provider_reference_is_unknown`.
9. The restart tests and the in-flight erasure and recovery tests now use the closing `w` fixture
   (a second `close()` is a no-op), so stores close even when an assertion fails.

Same limits as before: ruff check and format clean, py_compile clean, the new SQL statements run
against the real migrations in the scratch script; no test has been executed.

## Review

## Integration (orchestrator)

- Review: independent `slice-reviewer` round 1 **changes required** (2 major: DST-ambiguous
  preview times on 25 Oct 2026; expired proposals linked forever; 7 minor). All nine fixed by
  the implementer in `17d1e5a`; scoped re-review **approve**, no new double-send path. The
  orchestrator read the outbox claim/settle path and the reminder per-job isolation.
- Merged as `bc21ea8` (`--no-ff`). Implemented for Andrei's review; Andrei remains the
  accountable owner and reviewer of D6.
- Checks on the integrated commit `bc21ea8`, hosted CI run 40231264080 (no local test run is
  possible in this session): ruff, format, pyright, pytest **success on Windows and Ubuntu**;
  Ubuntu `1328 passed, 25 skipped, 6 deselected in 34.24s` (+126 tests); hygiene success. No
  model call, no `-m local_model` run due.
- Mode: fixture only (fake owner channel and fake calendar). No live provider adapter, no MCP
  action server, no quiet-hours digest, no bill allocation, no startup sweep beyond
  `recover_in_flight`.
- Human minutes: not reported; AI elapsed ≈ 20 min implementation + 5 min fixes, 10 + 1 min
  review, 10 min integration and CI; GPU 0; provider waits 0.

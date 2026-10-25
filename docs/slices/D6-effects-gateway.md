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

## Review

## Integration (orchestrator)

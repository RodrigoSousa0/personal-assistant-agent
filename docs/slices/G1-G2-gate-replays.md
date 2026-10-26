# Slice G1/G2 — fresh-state gate replays and receipt-driven closure

Read `docs/slices/CLOUD-SESSION-ENV.md`: no local test runs are possible; CI is the gate.

## Brief

| Field | Value |
|---|---|
| Package / tasks | Gates G1 and G2 (plan 13.3, 24.5), D6.4 receipt-driven closure (plan 8, AD-6), D5.5 reuse; FR-9, FR-10, FR-15, FR-16, FR-19, FR-20, FR-21 |
| Human owner / reviewer | both (integration); implemented by the orchestrator, reviewed by `slice-reviewer` |
| Base commit | `680a999` (D6 integrated at `bc21ea8`, F1 at `1ec9515`) |
| Branch | `claude/paa-orchestration-session-rqmr09` (orchestrator integration commit `c23845a`) |
| Mode | fixture only; scripted `FunctionModel`s; fake owner channel and fake calendar |

**Goal:** two executable fresh-state replays, `pa fixture g1` and `pa fixture g2`, plus
integration tests, that exercise the shared loop and the two contrasting workflows through the
real services; and the first receipt that may close an obligation.

**Paths:** `src/pa/ops/g_fixture.py` (new), `src/pa/app.py` (subcommands),
`src/pa/obligations/service.py` (`close_on_receipt`), `src/pa/db/obligations.py`
(`insert_event` accepts `window_id=None` for non-window history),
`tests/integration/test_gate_replays.py`, `tests/integration/test_receipt_closure.py`.

### Design decisions

1. Seeding reuses `pa fixture d5`'s scripted triage and specialist models (`seed_d5_workflow`,
   `fixture_role_model`, `cancel_d5_deadline`); no new model behaviour.
2. Owner channel = the study fixture's control chat (`conn_d4_study_chat`, `fixture_control`,
   `fixture_owner_handle`), as trusted configuration. Notices are `notify_owner` actions through
   `ActionService` + `Outbox` to `FakeOwnerChannel`; echoes are routed through `OwnerRouter` with
   `DurableSeenMessages` and `StoredSentMessages`.
3. G1's owner correction (style feedback) is staged **after** the last triage run: a staged
   source in the study chat would itself be windowed and triaged by the next replay. It is
   verified as the current fact answer plus a context-epoch advance (which fences every derived
   context built earlier).
4. `close_on_receipt` maps closure predicate → required `(capability, phase)`; only
   `calendar_readback → (calendar_move_event, domain_completed)` exists. Booking, payment and
   submission obligations stay open with `verifier_failed`: no weaker proof is accepted.
5. Both replays run startup recovery first (`recover_interrupted_specialist_claims`,
   `Outbox.recover_in_flight`), the first callers of those recovery paths.

### Acceptance (each maps to a test)

G1 (`test_g1_replays_the_shared_loop_from_source_to_owner_notice`): one obligation after a
duplicate delivery with no new event or run; unprompted next step via a separate specialist;
owner notice confirmed with one receipt; echo is `AssistantEcho`; reminder delivered once and
not again; cancellation retires obligation and reminder and nothing more is sent; correction is
the current answer and advances the epoch; exactly two notify actions/sent messages/attempts and
no other capability.

G2 (`test_g2_replays_schedule_change_and_deadline_through_the_same_services`): deadline
`needs_context`, schedule `proposed` with a proposed repair; move `awaiting_approval`; dispatch
before approval refused; owner approval through the router executes once and its replay is
refused; echoes suppressed; one move, read back, `domain_completed` receipt; the meeting closes on
that receipt with a `receipt_verified` history row; the deadline gets a notice, stays `active`,
and refuses the calendar receipt.

Receipt closure (`test_receipt_closure.py`): the meeting closes on its readback receipt;
unknown receipt and foreign owner never close; stale revision refused; kinds without a verifier
stay open.

Existing database refused for both commands (`test_gate_replays_refuse_an_existing_database`).

## Implementer report

Orchestrator-implemented. Static checks here: ruff check and format clean (224 files),
`py_compile` clean. Assumptions I could not run: the full replay under real pytest/pydantic-ai;
the count assertions (two notify actions in G1) depend on `deliver_due_reminders` proposing one
notice for the single due reminder.

## Review

- Independent `slice-reviewer`: **changes required**, no CI breaker expected. Fixed by the
  orchestrator: (1) two untested `close_on_receipt` guards now have tests (another obligation's
  receipt; an owner-notice `accepted` receipt on a meeting), and closing also requires an
  `action_caused` origin and a payload hash equal to the action's; re-closing on the same receipt
  is idempotent; (2) G1's cancellation claims were vacuous (the only reminder had already fired)
  and are reworded to what the replay observes; (3) the epoch baseline is read after staging, so
  only the feedback can move it; (5) typed parameters, a typed guard instead of a bare index,
  owner-channel configuration read from the fixture file; (7) raw SQLite handles closed with
  `contextlib.closing`.
- **Known limitation (finding 4), follow-up for the D6 owner (Andrei):** the approval request is
  itself a `notify_owner` action, so its text, which carries the clear one-use nonce, is stored in
  `actions.payload_json`/`preview` next to the payload hash. Approval still requires a strict
  command from the configured owner on the control chat, so a database reader cannot approve
  through the router, but the nonce is no longer "shown once, never stored". Options: an
  adapter-side template that injects the nonce at send time, or redacting the stored text after a
  confirmed send. In G2 the "owner" reply is simulated by the replay reading the request it just
  rendered; it demonstrates the exact-consent path, not independent human consent.

## Integration (orchestrator)

- Integrated on the session branch: `c23845a`, review fixes `4c1d3f4`.
- Checks on the integrated commit `b06d257`, hosted CI run 40232829217 (no local test run is
  possible in this session): ruff, format, pyright and pytest **success on Windows and Ubuntu**;
  Ubuntu `1590 passed, 25 skipped, 6 deselected in 38.67s` (skips are Windows-only Edge/ACL
  tests); hygiene (pre-commit incl. detect-secrets) success. No model call, no `-m local_model`
  run due (all model use is `FunctionModel`/`TestModel`).
- G1/G2 status: **fixture replays pass**; this is not a live gate pass (no real sources, owner
  transport, calendar or human approval).

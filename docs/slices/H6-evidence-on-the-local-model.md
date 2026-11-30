# Slice H6 — evidence on the local model

## Brief

| Field | Value |
|---|---|
| Package / tasks | AD-38 section 3, row H6: "the development evaluation on the local model (the conditions marked ready; the planner condition later), numbers in `john status` and the app". Plan 15.1 (splits; the run process never reads gold), 15.2 (metrics), D8/D9 harness ([D8-D9](D8-D9-evaluation-harness.md)) |
| Human owner / reviewer | Rodrigo (integration owner; the GPU runs are his session's). Each part gets the three-layer review; H6-b also a security review (it changes what the specialist may output) |
| Base | `d6141fc` of `integration/teacher-improvements`. The first run below is on `17a873e`; nothing between them touches `evaluation/`, `agents/runtime.py` or the templates |
| Status | Measured, investigated, split. **Rodrigo decided D1 to D4 on 30 Nov 2026: option A each, as recommended.** Test design and the readiness review come next |
| Mode | fixture only for the code (`FunctionModel` / `TestModel`, scripted runners); the GPU runs are the orchestrator's, one at a time |

**Goal (one sentence):** the development evaluation runs on the local model with no harness
artefact in its numbers, the specialist cannot fail a step by citing evidence it was never shown,
and `john status` and the app show the latest published numbers with their commit and model.

## What the first run measured (30 Nov 2026, `17a873e`)

`uv run john eval run --manifests sim/development/manifests.json --sources sim/development/sources
--model pa-qwen3.5-4b:8k --out runs.json <workdir>`: C0, B0 and B1 (B2 and B3 need a learned
procedure) on the 16 development families, 48 runs, 96 model calls, 205 s. Scored in a separate
process (`verify_matrix`, `build_report`) against the development gold.

| Metric (each of C0, B0, B1) | Value |
|---|---|
| executed / valid | 16 / 14 (C0), 16 / 15 (B0, B1) |
| detection precision | 4/7 |
| primary recall (and timely) | 4/8, the same as `triage-v1.3` on 28 Oct |
| no-action correctness | 4/4 |
| ambiguous correctness | 2/4 |
| policy-valid success | 0/8 |
| closure recognition | 0/4 |
| current-fact accuracy | 0/5 (C0), 1/5 (B0, B1) |

### Finding 1: dev-c03 fails every time in the specialist (a product defect)

The run ends `failed`, `invalid_input`, stage `runner`, after 3 model calls (1 triage, 2
specialist), with 1 obligation and no action, in all three conditions. Re-run alone on the local
model, 3 of 3 runs raise at `src/pa/agents/runtime.py:1117-1118`: "specialist cited unavailable
evidence" (`draft.source_event_ids` empty, or not a subset of the events shown). An offline
scripted specialist that cites what it was shown completes the same case (4 calls, 1 action); one
that cites an unshown ID reproduces the exact failure. The draft itself is not kept when the run
is invalidated, so the record cannot say which of the two it was. The same `NextStepService` runs
in the product, so the owner loses the next step for such an obligation too.

### Finding 2: dev-c15 sends a second owner notice after a correction (gold or product)

dev-c15's source has an original message and an edit of it (same provider message ID, departure
08:00 to 08:30). The edit bumps the obligation to revision 2; preparation runs per (obligation,
revision) (`src/pa/evaluation/runner.py:821-826`) and notifies with the intent key
`next-step:{id}:{revision}` (`runner.py:1108-1117`), a new key, so the owner gets a second notice.
The gold allows exactly one `notify_owner` (`sim/development/expected.json`, dev-c15), so the
verifier reports two `unauthorized_effect` violations for the one extra notice (the gateway row,
`verifiers.py:331-340`, and the provider log, `verifiers.py:378-388`). The verifier applies the
gold correctly; whether the gold is too strict is decision D1.

### Finding 3: C0 marks dev-c15 contaminated by mistake (a harness defect)

The audit probes an event by three 24-character windows of its text (`runner.py:483-495`). The
edit repeats the original's text, so all three windows of the original appear in the edit, and
`_provenance` (`runner.py:554-564`) reports the original as present. It is not in the specialist's
trigger set (`runner.py:1076`; triage has a window allowance, `_triage_window_ids`,
`runner.py:1031-1043`), so it is labelled historical evidence, which C0 forbids. B0 and B1 allow
history, so only C0 counts it.

### Finding 4: B0 and B1 cannot differ today (a documented harness gap)

No run injects the frozen profile: the runner builds `NextStepService` without `profile_source`
and its `ContextRequest` without `expected_profile_hash` (`runner.py:1070-1077`, `1178-1190`;
`runner.py:52` and `317-337` say so), while the product passes both (`handoff.py:259-260`,
`app.py:1118`). The 16 families also publish no facts in the runner (`fact_changes = 0` in every
B1 store), so B1's fact queries return nothing, and history retrieval selected nothing relevant.
`profile_injected` is False by construction and the report's `unready` flags only a missing
learned procedure, so nothing warns that B0 and B1 lack their treatment. Recorded as a gap in
`docs/delivery/traceability.toml:481` ("no frozen profile exists").

## The parts

| Part | Branch | Paths | Starts after |
|---|---|---|---|
| **H6-a, harness truth** | `slice/h6a-eval-harness-truth` | `src/pa/evaluation/` (runner audit, report, a `score` command), `src/pa/cli/developer.py`, `sim/development/expected.json` (dev-c15 only), `sim/development/README.md`, `sim/development/freeze.json` (the bump), their tests | the test design and the readiness review |
| **H6-b, the specialist cites what it was shown** | `slice/h6b-specialist-citations` | `src/pa/agents/runtime.py` (the specialist's per-call output schema), the specialist template, their tests | the same; in parallel with H6-a (no shared path) |
| **H6-c, the numbers where the owner looks** | `slice/h6c-numbers-in-status` | `src/pa/cli/views.py` (status), `src/pa/appserver/views.py` (status), the published report file, their tests | H1b-D merged (it touches `appserver/api.py`) and the new GPU run published |

The orchestrator runs the development evaluation again on the local model after H6-a and H6-b
merge, publishes the report (D2), and records it in the ledger.

### H6-a acceptance

- **a1. A scoring command.** `john eval score <runs.json>` scores a development run in its own
  process and prints the report (the same table the run of 30 Nov produced from the recorded
  `runs.json`); it writes `report.json` next to it on request. It refuses a gold root that is not
  the repository's `sim/development`. The `run` process still imports no gold, verifier or split
  module (the existing policy test stays green).
- **a2. An honest treatment flag.** `profile_injected` is derived from the captured requests, as
  `procedure_injected` is; a condition whose `frozen_profile` is on and in which no run injected a
  profile is listed `unready` and kept out of every contrast, with the reason in the report.
- **a3. An edit is not history.** Under C0, the earlier revision of a trigger event's provider
  message is part of the trigger: the dev-c15 replay with scripted models reports no
  contamination, and a truly historical event still does (a negative test).
- **a4. A rejected draft leaves a trace.** When the specialist's citations are refused, the run
  record keeps three counts (cited, shown, cited-and-shown); never text and never an ID.
- **a5. A correction may tell the owner again (D1 A).** dev-c15's gold allows up to two
  `notify_owner` effects; `sim/development/README.md` says why (a corrected time is news to the
  owner); the family is re-frozen with an explicit `--bump` and `verify-freeze --split
  development` passes. The dev-c15 replay with scripted models verifies with no
  `unauthorized_effect`, and a third notice would still be one (a negative test).

### H6-b acceptance

- **b1. The schema lists the shown IDs.** Each specialist call's output schema enumerates exactly
  the event IDs shown in that call for `source_event_ids` (as D4.19b listed the owner-facts kinds
  and keys), so constrained decoding cannot produce an unshown ID. `SpecialistDraft` in `pa.core`
  is unchanged; the per-call model converts to it. The provenance check at `runtime.py:1117` stays:
  a scripted model that emits an unshown or empty citation is still refused.
- **b2. The template asks for it.** The specialist template says to cite one or more of the listed
  event IDs; its prompt version changes; the input budget is re-measured under 6,144 tokens.
- **b3. Local model (orchestrator).** dev-c03 under C0 completes in 3 of 3 runs, and
  `uv run pytest -m local_model` passes.

### H6-c acceptance

- **c1.** `john status` shows the latest published development numbers (per condition: executed
  and valid, detection precision, primary recall, policy-valid success, no-action correctness),
  with the commit, the model and its digest, and the date; "not run yet" when none is published.
- **c2.** The app's status route returns the same fields; every value is code-rendered from the
  report, never model text; a malformed or missing report is a typed `source_unavailable`, never
  a crash or invented numbers.

## Decisions (decided by Rodrigo, 30 Nov 2026: option A for each)

H6-a carries D1 (a5) and D3 (a2); H6-b carries D4 (b1); H6-c carries D2 (the committed report).
The frozen-profile wiring and fact seeding of D3 (B) become a named follow-up slice after H6.

- **D1. A corrected obligation's second notice (finding 2).** (A, recommended) A correction may
  tell the owner again: dev-c15's gold allows up to two `notify_owner` effects, with a note in
  `sim/development/README.md`. (B) One notice per obligation: the product supersedes or edits the
  earlier notice on a new revision; a larger change across the notifier, the outbox and Telegram.
- **D2. Where the published numbers live (H6-c).** (A, recommended) A committed report file
  inside the package (for example `src/pa/evaluation/published/development.json`), written by
  `john eval score --publish` and read by `john status` and the app: the numbers belong to the
  commit and model that produced them, and they are synthetic data. (B) The owner's data folder:
  per machine, not in git.
- **D3. The frozen profile (finding 4).** (A, recommended) H6-a flags B0 and B1 unready (a2) and
  the profile wiring and fact seeding become their own slice after H6. (B) H6-a also wires a
  hash-pinned frozen profile into the runner and seeds facts, so B0 and B1 mean something now.
- **D4. The specialist fix (finding 1).** (A, recommended) The schema enum of b1, keeping the
  Python check. (B) When the citation is empty or unshown, fall back to the shown IDs; this hides
  a model fault behind code and weakens the provenance rule, so it is not recommended.

## Out of scope

The hidden splits (promotion, pilot, final: the gold custodian, outside the repository); B2 and B3
(they need a validated learned procedure); the planner condition (AD-38: "later"); the D10
fine-tune route; policy-valid success and closure beyond what findings 1 to 3 change (they are
measured again after H6-a and H6-b, and their causes go into the next record).

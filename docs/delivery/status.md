# Delivery status

Working ledger for the implementation (plan section 21.2). The orchestrator updates it after each
integrated slice. Status values: `not_started`, `in_progress`, `blocked`, `verified`, `deferred`.
Mode values: `fixture_only`, `live_limited`, `live_pass`, `blocked`. A row is `verified` only with
its acceptance evidence on an integrated commit; generated files alone do not count.

## Packages

| ID | Package | Owner / reviewer | Status | Mode | Evidence (commit, tests, docs) | Next dependency |
|---|---|---|---|---|---|---|
| D1 | Runtime and account gates | Rodrigo (model), Andrei (sources) | in_progress | fixture_only | `docs/probes/results.md`; model/runtime subchecks only | Source probes (owner present) |
| D2 | Shared core, storage, safe fixture | both | in_progress | fixture_only | D2.2 contracts v1.3 (pending Andrei's review); D2.3 store `a1e5be3`; D2.4 modes, SecretStore, personal-storage gate `cfad178` (personal mode correctly refused on this laptop: encryption not verified); D2.5 `pa fixture run` `b2528c1` | Andrei's contract and schema review (D2.6); GitHub remote and CI run |
| D3 | Sources and owner channel | Andrei | in_progress | fixture_only | Synthetic chat adapter, strict owner router, trigger windows (migration 002) `b2528c1` | Live WhatsApp read probe (owner present); echo suppression before D6 |
| D4 | Triage, memory, obligations | Rodrigo | not_started | — | Prompt/schema evidence only (scratch, see S5 notes below) | Window-context decision (below) |
| D5 | Proactive travel research | Rodrigo | not_started | — | — | D3-read, D4 |
| D6 | Effects, receipts, reminders | Andrei (policy: both) | not_started | — | — | D5 notify |
| D7 | Learned procedure | Rodrigo | not_started | — | — | D6, D8 dev data |
| D8 | Data, harness, gold custody | Andrei | not_started | — | — | D2 (dev assertions), D7 for freeze |
| D9 | Experiment and analysis | Andrei (method review: Rodrigo) | not_started | — | — | G3, G4 |
| D10 | Training route probe | Rodrigo | not_started | — | — | Separate environment |
| D11 | Integration, report, defence | both | not_started | — | — | All |

## Slices

| Slice | Tasks | Implementer / reviewer | Base → merged | Human min (R / A) | AI elapsed | GPU min | Provider waits | Result |
|---|---|---|---|---|---|---|---|---|
| S0 | Environment, G0 runtime probes | setup session | `e4ed7ab` → `9f8d08c` | — | — | ~2 | — | doctor, probes, MCP smoke, 45 tests |
| S1 | D2.2 core contracts v1 (+v1.1 owner commands/windows, v1.2 strict lease/close fields, v1.3 `triage_window`) | orchestrator / Andrei (pending) | `1759a01` → `877591a`, `e160feb`, `b7d80ca`, `54a1858` | R: ask · A: 0 | ~45 min | 0 | — | 60 contract tests; automated security review caught half-filled lease/close fields (fixed) |
| S2 | D2.3 event and job store | slice-implementer / slice-reviewer + orchestrator | `7226681` → `a1e5be3` | R: ask · A: 0 | ~35 min (18 impl, 2 review, 15 integration) | 0 | — | 52 store tests; 154 pass integrated; review approve; 3 test gaps + leased-job revocation gap fixed before merge |
| S3 | D2.4 modes, SecretStore, storage gate | slice-implementer / slice-reviewer + orchestrator | `52b0eef` → `cfad178` | R: ask · A: 0 | ~40 min est. (impl split by a tool rate limit; ~6 min after resume, 3 review, ~15 integration) | 0 | — | 254 pass integrated; review approve; erased-body read gap (D2.3 code) + 3 minors fixed |
| S4 | D3 fixture chat, owner router, windows, `pa fixture run` | slice-implementer / slice-reviewer + orchestrator | `52b0eef` → `b2528c1` | R: ask · A: 0 | ~55 min est. (impl split by the rate limit; ~9 min after resume, 4 review, ~25 integration) | 0 | — | 441 pass integrated; review approve, ~60 adversarial router inputs, no bypass; stranded window job + brief error (windows) fixed |
| — | Migration 002 (windows, `triage_window`) | orchestrator | `bc2aa6b` → `54a1858`, fix `0117491` | — | ~15 min | 0 | — | **`54a1858` was red for one commit** (a test pinned schema version 1; merged through a pipeline that ignored pytest's exit code). Fixed in `0117491`; merges now gate on the test command's own exit status |
| — | S5 prompt/schema scratch probe | orchestrator | not committed | — | ~10 min | ~1 | — | Quote-based schema: "Natal" + tentative + travel 3/3 (thinking off, ~1.6 s, ~94 output tokens); cancellation not expressible without open-obligation context |

Tool interruption: a Claude usage limit stopped both S3 and S4 implementers mid-slice (about 16:00 to
17:20 on 22 October); both resumed from their saved worktrees with no lost work. Not a provider wait
of the application.

## Gates

| Gate | Status | Evidence |
|---|---|---|
| G0 | partial | Runtime, model, context, thinking, SQLite engine, tz, contracts: pass (`docs/probes/results.md`, G0 gate report). Storage admission now has a working fail-closed gate (`pa doctor` in personal mode); on this laptop it refuses because volume encryption reads `0` (not verified). Sources, OAuth lifecycle, bank, flight route, training route: not checked |
| G1 | not started | Duplicate/changed fixture → one event and one job, owner route and windows pass on `b2528c1`; still needs D4 (one obligation from the windows) and the first flight-search fixture |
| G2–G6 | not started | — |

## Calibration (after the first completed implementer slices, plan section 12)

Recorded 22 October 2026 after S2–S4, the first three slices that went through the full cycle
(brief → implementer → reviewer → orchestrator diff read → fix → merge → integrated checks). S1 and
the migration were orchestrator-only.

**What was measured**

| Quantity | Observed | Forecast (plan 12) |
|---|---|---|
| Human active minutes | **not recorded yet** — Rodrigo to supply; Andrei 0 so far | D2 2–3 h combined, D3 3–5 h |
| AI elapsed (orchestrator + subagents) | ≈ 3 h 15 min wall time for S1–S4 plus migration and probes, excluding the ~80 min usage-limit pause | not forecast (separate quantity) |
| Integration repair | Every implementer slice needed orchestrator fixes before merge: S2 4, S3 5, S4 5 (one major each in S3/S4) | not forecast |
| GPU occupancy | ~1 min (scratch extraction probe); local-model suite not needed (no slice called the model) | — |
| Provider waits | none (fixture only) | — |

**Observations**

1. **Review finds real defects every time.** The independent reviewer, the automated security
   review and the orchestrator's own diff read each caught at least one defect that tests passed
   with: a revoked connection's leased job could still commit; an erased body stayed readable when
   shared; intake could strand a window job; half-filled lease fields were valid. Keep all three
   review layers; none is redundant.
2. **Brief errors propagate faithfully.** S4's wrong window acceptance item was implemented as
   written and only caught at integration. Briefs need the same scrutiny as code: check each
   acceptance item against the plan section it cites.
3. **The orchestrator's merge gate must use exit codes,** not output tails (one red commit).
4. **Parallel slices worked** on disjoint paths with one shared-contract change landed by the
   orchestrator first; no merge conflicts.
5. **D2 and most of D3-fixture took one AI session.** The human effort cannot be compared with the
   forecast until Rodrigo records his minutes; the AI-side pace suggests the human review/decision
   load, not implementation, will set the schedule.

**Revised remaining estimate:** withheld until human minutes are recorded (plan 12 forbids a
speed multiplier from AI time alone). The 26–29 October fixture flagship target remains plausible
on the AI side: S5 (D4 triage) and S6 (D5/D6 notify) remain, each larger than S2–S4.

**Decisions needed before S5** (stop point; see the session report)

1. **Window context for triage.** Under the plan's 60 s quiet default, a reply 3 minutes after the
   question lands in its own window; "Sim, depois dos exames. Vejo voos amanhã." alone lacks
   "Natal". Options: (a) give every triage call a bounded, fixed lead-in of the chat's previous
   window as part of the trigger (same for all conditions, counted in the budget); (b) raise the
   chat quiet default (for example 10 minutes); (c) keep windows separate and rely on D4 linking
   with the open obligation from the first window. Recommendation: (a).
2. **Encryption at rest** for the personal data directory on Windows 11 Home (BitLocker status reads
   `0`): enable Device Encryption if the hardware supports it, or choose another verified option.
   Personal mode stays refused until then.
3. **Data-directory ACL**: check the real `%LOCALAPPDATA%\\personal-assistant-agent` once; if it
   lists `OWNER RIGHTS`, decide whether that principal is acceptable.
4. **Contract review**: Andrei reviews `src/pa/core/` (v1.3) and migrations 001–002 (D2.6).
5. **Human minutes** for S1–S4.

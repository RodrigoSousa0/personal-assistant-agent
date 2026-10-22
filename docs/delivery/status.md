# Delivery status

Working ledger for the implementation (plan section 21.2). The orchestrator updates it after each
integrated slice. Status values: `not_started`, `in_progress`, `blocked`, `verified`, `deferred`.
Mode values: `fixture_only`, `live_limited`, `live_pass`, `blocked`. A row is `verified` only with
its acceptance evidence on an integrated commit; generated files alone do not count.

## Packages

| ID | Package | Owner / reviewer | Status | Mode | Evidence (commit, tests, docs) | Next dependency |
|---|---|---|---|---|---|---|
| D1 | Runtime and account gates | Rodrigo (model), Andrei (sources) | in_progress | fixture_only | `docs/probes/results.md`; model/runtime subchecks only | Source probes (owner present) |
| D2 | Shared core, storage, safe fixture | both | in_progress | fixture_only | D2.2 contracts v1.2 `b7d80ca` (pending Andrei's review); D2.3 store `a1e5be3` | D2.4 storage gate (S3), D2.5 fixture run (S4) |
| D3 | Sources and owner channel | Andrei | not_started | — | — | D2 |
| D4 | Triage, memory, obligations | Rodrigo | not_started | — | — | D2 |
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
| S1 | D2.2 core contracts v1 | orchestrator / Andrei (pending) | `1759a01` → `877591a` | R: ask · A: 0 | ~30 min | 0 (checks only) | — | 57 contract tests; 99 unit tests pass on the integrated commit |
| S2 | D2.3 event and job store | slice-implementer / slice-reviewer + orchestrator | `7226681` → `a1e5be3` | R: ask · A: 0 | ~35 min (18 impl, 2 review, 15 integration) | 0 | — | 52 store tests; 154 pass on the integrated commit; review: approve, 3 minor gaps + 1 security finding fixed before merge |

## Gates

| Gate | Status | Evidence |
|---|---|---|
| G0 | partial | Runtime, model, context, thinking, SQLite engine, tz, contracts v1: pass (see `docs/probes/results.md`, G0 gate report). Sources, OAuth lifecycle, bank, flight route, storage encryption, training route: not checked; fixture work proceeds |
| G1–G6 | not started | — |

## Calibration (after two completed vertical slices, plan section 12)

Not yet recorded.

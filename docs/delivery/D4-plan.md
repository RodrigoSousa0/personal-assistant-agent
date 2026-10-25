# D4 completion plan and teammate handoff

Updated 25 October 2026. Integration owner: Rodrigo; shared contract/schema review: Andrei.
This document is deliberately self-contained. BigBrain is the design authority, but following
this implementation does not require access to Rodrigo's vault or this chat.

## Goal and authority

User request: finish D4 and D5 and leave the information in this repository for Andrei.
Base: `1882631`. Rodrigo authorized GPU use on 24 October 2026. Only the integration owner runs
local-model checks, one at a time. Fixture demonstrations remain offline by default.

D4 turns selected source evidence into current facts and tracked obligations, accepts explicit
owner corrections/preferences, prepares deterministic linked Markdown views and computes a
bounded schedule repair. It does not deliver messages, change a Calendar, close work without
its receipt, activate skills or connect personal accounts.

Design sources: synchronized [development plan](../plan/development-plan.md) 3.3–3.6,
6–9, 14, 21 and 24 (including 24.9–24.10); [execution backlog](../plan/implementation-backlog.md)
D4.1–D4.7 and its later continuations; [PRD](../plan/requirements.md) FR-11–14/21/27/29–32;
[architecture](../plan/architecture.md) AD-4/16/17/19/22 and H-14. The full 13-document
source inventory and checksums match BigBrain as verified on 25 October.
Existing code and newest delivery ledger entries override stale top-level progress rows.

The 25 October continuations are integrated fixture slices: D4.4c (`349471e`) improves bounded
original-evidence selection; D4.2c (`b704c74`) enforces versioned predicate contracts, confirmed
entity kinds, scalar/set semantics, legacy quarantine and bounded traversal with additive
schema 9. Their [retrieval](../slices/D4.4c-context-quality.md) and
[registry](../slices/D4.2c-predicate-contracts.md) reports carry exact acceptance evidence.
The fresh public diagnostic found incomplete answers and blocked tool requests; it does not
establish general answer-quality or token savings. D4 remains `in_progress` / `fixture_only`
until joint review and the personal-storage/live-source gates pass.

## Task map and acceptance

| ID | Required behavior | Existing evidence / remaining work |
|---|---|---|
| D4.1 | Tool-free typed extraction, exact spans, uncertainty, bounded repairs | Existing triage/recovery `563e81b`; measured prompt and owner-commitment safeguard preserved. |
| D4.2 | Confirmed identity; effective/known-time apply/retract/supersede | Existing `688fc25`; D4.2c `b704c74` adds confirmed kinds, versioned scalar/set contracts, legacy quarantine and traversal gating. |
| D4.3 | Stable obligation IDs, idempotent linking, revision/receipt lifecycle | Existing `f2bdb34`; only ObligationService creates obligations. |
| D4.4 | Scoped lexical retrieval, condition allowlist, complete prompt admission and stale-output fencing | Existing `bdb8c6e`/`6659aae`; D4.4c `349471e` adds phrase priority before the fixed candidate cap and better contiguous excerpt windows. Actual vectors are not implemented; optional development comparison and pilot freeze remain an explicit D1/D4 gate. |
| D4.5 | Authenticated typed correction/preference path, stale proposal invalidation, hash/revision-checked linked Markdown | Integrated in `c5adf29`: feedback, local preparations and deterministic projections; stale edits, erasure, mixed support and replay have regression coverage. |
| D4.6 | Real source→validated facts→obligation→context composition | Integrated in `c5adf29`: atomic publication and executable synthetic demonstration cover rollback/replay, correction, erasure and injected input. |
| D4.7 | Repair one flexible block after a meeting changes | Integrated in `c5adf29`: bounded UTC enumeration preserves a legal placement, otherwise proposes the earliest legal slot or explicit infeasibility. Target/source pins remain required; D6 applies approved changes later. |

## Decisions for this implementation

- Ruling: reuse the clean existing managed worktree, now on `slice/d4-completion` to cover the
  user's full D4 request (initial branch name was `slice/d4.5-corrections-projections`).
  Each independent implementer/reviewer gets a separate native worktree and synthetic DB.
- Ruling: publish managed Markdown as an owner-scoped SQLite projection payload. Its API exposes
  stable page identity, description, links, source/fact revision pins, cutoff, epoch and exact
  content hash. This lets erasure clear private content in the same transaction. There is no
  physical file watcher or automatic uncontrolled mirror. An explicit file copy is a delivered
  local artifact; managed erasure cannot retract copies already handed to a client.
- Ruling: Markdown edits are authenticated typed correction proposals against an exact current
  page hash. Editing arbitrary text never directly changes canonical facts or permissions.
  Database facts remain authoritative. Fixed projection descriptions avoid retaining arbitrary
  private description strings after deletion. Refresh rebuilds from retained canonical support.
- Ruling: fact/preference/style/timing feedback is separate from permission. A permission change
  submitted through memory feedback is denied. No new action policy or model-facing tool.
- Ruling: pending preparations are read-only local records, not D6 actions/approvals. Context
  epoch or obligation revision changes invalidate them atomically and erase buffered content.
- Ruling, refined after code inspection: expose the existing fact and obligation write logic
  as caller-transaction methods, then publish both in ONE short writer transaction after the
  model output is durable. No model/network/file I/O occurs inside it. This avoids the fact/link
  crash gap; rollback and cached-output replay are tested. Existing independent service APIs
  delegate to the same methods, preserving their normal guards. Fact mutation replay preserves
  the original full payload, including expected_revision, after later slot changes.
- Ruling: keep exact quotes from the existing triage schema as whitelisted uncertain candidates;
  do not convert a holiday, airport or model inference into confirmed dates/preferences. Typed
  synthetic schedule input provides definite instants for the repair fixture. Generic extraction
  across all real sources remains unverified.

## Work sequence and ownership

1. Integration owner: baseline, shared contracts, migration007 and transaction seams.
2. Disjoint implementers after contract freeze: feedback/preparation services; projection service.
3. Integration owner: deterministic scheduling, source/fact/link publication integration and CLI.
4. Independent read-only review; reproduce/fix substantive findings with failing regressions.
5. Integrate each slice locally; run ruff, format, pyright and the entire offline suite on main.
   Run the serialized local-model regression queue now GPU use is authorized. Record exact outputs.
6. Update delivery status, this handoff and BigBrain distillates; recoverably archive temporary
   worktrees when possible. Keep the app-required primary workspace aligned to the final result.

Protected: secrets, personal runtime data, hidden gold, live providers, lockfile/dependencies,
action policy and hook configuration. Root alone changes core records and DB schema. Andrei's
remaining D3/D6/D8/D9 work is not reassigned by this D4 request.

## Required failure evidence

Wrong owner/channel, stale page hash/revision, duplicate mutation with changed payload, forged
source/fact pin, erased or old-generation source, correction during publication, mixed/sole
support erasure, rollback, DB restart and no resurrection. Scheduling: half-open busy boundaries,
overlapping windows, impossible deadline, candidate cap, stable ordering, fixed events untouched,
and Brussels DST on25October2026. Joined flow: unprompted input, negative/injected input,
unchanged replay with no new inference, crash after fact commit, and erasure before task linking.

## Running and continuing

Use Python3.12 and `uv sync --locked`. Offline checks:

```powershell
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv run pytest
```

Local-model checks run separately from the offline suite, in the integration owner's session.
The final implementation section gives the exact fixture command, module/API map, acceptance
matrix, integrated commit, observed checks, review findings and remaining external gates.

## Progress

- Context/isolation: clean detached1882631 reused; created slice/d4.5-corrections-projections.
- Baseline: locked sync; lint passed; format132; types0; offline980passed/1skip/5local-model
  deselected in199.38s. No GPU calls started.
- Read-only gap scout confirmed that existing triage only links obligations and never calls
  FactService; `/correct` is recognized but not dispatched. This is included in D4.6 work.

- Shared seam d49f042: core records/schema007, fact transaction helper and tests. Two disjoint
  workers consumed it. Root's schedule implementation passed12counterexample tests; source/fact/
  task publication and old obligation/replay regression suites passed56checks. Scoped fact reads
  now preflight32768bytes per payload/256mutations before hydration (RED→GREEN observed).

## Implemented API map

| File | Entry point / responsibility |
|---|---|
| `ingest/publication.py` | `FactPublishingLinker.create_or_link`: one transaction for validated candidate fact and obligation link. Fixture identity seeding is restricted to fixture transport/mode. |
| `memory/feedback.py` | `FeedbackService.apply`: authenticated fact, preference, style or timing correction; rejects permission changes. Idempotent content-free receipts survive erasure. |
| `memory/core_projection.py` | `ProjectionService.publish/get/refresh/submit_edit`: revisioned, hash-pinned linked Markdown with current support. Refresh prunes owned erased links; unknown/foreign links still fail. |
| `obligations/preparations.py` | `PreparationService.prepare/get`: bounded read-only drafts pinned to owner epoch, obligation revision, canonical evidence and fact revisions. |
| `obligations/planning.py` | `repair_schedule`: preserve a legal placement, otherwise bounded earliest-fit search; return a precise proposed target or explain infeasibility. |
| `ops/d4_fixture.py` | Executable fresh-state acceptance through the real services; no Ollama construction or external effect. |
| `db/migrations/007_corrections_projections.sql` | Corrections, preparations, page records/edges; atomic epoch invalidation and erasure. |

Run the demonstration from the repository root:

```powershell
uv run pa fixture d4
# Or preserve a fresh synthetic database at an explicit NEW path:
uv run pa fixture d4 --db C:\Temp\pa-d4-new.db
```

An existing file is refused before modification. The final `D4_DEMO` JSON reports observed
checks: one scripted inference, replay without additional inference, exact candidate/source/task
lineage, restart, changed current answer with earlier knowledge preserved, stale edit/draft
rejection, style affecting the next preparation, legal repair and mixed/sole-support erasure.
The study obligation stays open; `effects_dispatched` is zero.

## Independent review and proof

Code at `100c78b` passed 109 independently run targeted checks. Review found one P2: an erased
linked page prevented a mixed page from rebuilding its surviving facts. Root reproduced RED,
fixed it in `10839a2`, and the reviewer independently passed the original reproducer plus
28 projection/migration checks. No remaining D4 review findings. Existing local-model regression
queue: **5 passed, 1,085 deselected in 27.23 seconds**, serialized after Rodrigo allowed GPU use.
Final full-suite and integrated-main results are recorded in the delivery ledger.

Managed payloads have explicit UTF-8 byte/fanout caps before hydration. Source/fact/task writes
roll back together. Corrections, source erasure and obligation updates clear pending preparations
and page payloads in the same transaction. A local return is a synchronous handoff; managed
erasure cannot retract copies already delivered outside the database.

## Continuation and limits

[D5's bounded specialist/browser implementation](D5-plan.md) is integrated in `c5adf29`.
Use [the full checked-in plan](../plan/README.md) for D1–D11 sequencing. This closeout starts
no further package; Andrei retains D3/D6/D8/D9 work and shared contract/schema review.

**Erasure coverage (25 October review):** the D4 fixture covered facts, aliases, pages and preparations only. Migration 010 extends erasure to obligation titles and due labels and to cached triage output, makes connection forget erase its sources, and enables secure delete plus a WAL checkpoint so erased bytes leave the database file. Delivered copies outside the database still cannot be retracted.

Retrieval is exact/FTS, without vectors. Plan 3.3 permits freezing bounded FTS; a measured optional
embedding comparison and the formal shared pre-pilot retrieval/profile freeze remain D1/D8
gates. No vector-specific submitted commitment is claimed fulfilled. D4's fixture implementation
does not establish protected personal storage, live source correctness, representative performance,
actual notices or Calendar writes. D6 refreshes feasibility/revisions and obtains owner approval
before applying any proposed repair. G1/G2 retain those integration dependencies.

Rollback: disable the new fixture command/caller and retain the previous fact/obligation services.
Migrations 007–009 have no downgrade; old code refuses newer schema versions. Recreate synthetic
databases. Before a future personal upgrade, use a verified backup; never restore erased content.

# Project plan: start here

These checked-in snapshots let Andrei and Rodrigo follow the same project plan without needing
access to Rodrigo's BigBrain vault or a private chat. All 13 source documents were rechecked
against BigBrain on 25 October 2026, with no missing documents or source drift.
Source-relative paths, UTC verification time and source/repository SHA-256 values are in
[manifest.toml](manifest.toml). Repository checksums normalize line endings to LF so verification
works on Windows and Linux. Repository hooks also format embedded Python examples; source
checksums preserve their original provenance. These are requirements, not proof
that features work.

Read in this order:

1. [Current implementation status](../delivery/status.md) — integrated evidence and open gates.
   [D1–D3 verification](../delivery/D1-D3-audit.md) separates completed foundation slices from missing live/provider work.
2. [D4 completion plan and handoff](../delivery/D4-plan.md) — current work, rulings, APIs and checks.
   [D5 specialist/browser handoff](../delivery/D5-plan.md) continues the same source-to-preparation loop.
3. [Development plan](development-plan.md) — scope and sequencing; section 24 overrides earlier
   sections. Sections 3.3–3.6 carry context/wiki/personal-skill refinements; sections 24.9–24.10
   specify bounded evidence quality and enforced relationship semantics. Architecture AD-22
   and FR-13 match that continuation.
4. [Requirements / PRD](requirements.md) — stable FR-1–FR-32 and NFR-1–NFR-8 acceptance IDs.
5. [Architecture](architecture.md) — ownership, source/fact/action boundaries and hardening.
6. [Execution backlog](implementation-backlog.md) — D1–D11 task cards and error-revealing checks.

[Complete imported planning bundle](source-index.md) includes **all 13 source documents**:
the full project folder, its working notes/reviews, and the complete implementation backlog.
Andrei does not need BigBrain access to follow these task cards and their decision history.
`AGENTS.md`, the orchestrator kickoff and the D4 handoff now point to these repository copies
and the same current sections.

## Work split and dependencies

Rodrigo currently owns D4, D5, D7 and D10. Andrei owns the remaining source integrations (D3),
delivery/effects (D6), data/gold/harness (D8), and experiment/analysis (D9); shared policy/core/schema
review and integration/reporting remain joint. Current execution is Rodrigo-only: a plan entry
does not authorize an agent to take over a partner's paused work.

Use synthetic fixtures until protected-storage and live-account gates pass. Model output is
untrusted; services own policy and mutation. Calendar changes/messages require the exact D6
approval/dispatch/receipt path. A successful model run does not complete an obligation. D4's
local results do not pass delivery or full-project G1/G2 on their own. Hidden evaluation gold
stays outside this repository and outside the runtime.

## Keeping the plan current

- Record real implementation evidence in `docs/delivery/status.md` and the relevant slice report.
- Keep acceptance IDs and distinguish fixture, live-limited, live-pass and blocked operations.
- Update these snapshots together with their manifest when the authored design changes. Never
  silently replace tested behavior with aspirational wording or mark a task complete from files
  or test counts alone. Rodrigo can synchronize agreed planning changes with BigBrain.
- `[[wiki-links]]` and some relative links inside snapshots refer to background BigBrain notes.
  The six links above provide the operational route; no external vault is required to implement
  the task cards. Background links were preserved rather than silently rewritten.
- Never include real account/session data, credentials, hidden gold or private runtime files in
  a plan update. No source dataset, account connection or provider effect was copied here.

## Safe verification

```powershell
uv sync --locked
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv run pytest
```

The default suite is offline. Local-model tests/probes are separate and serialized by the
integration owner. Rodrigo authorized GPU use on 24 October 2026 for D4/D5 verification.
The deterministic D4/D5 demonstrations remain CPU-only by default.

Verify snapshot integrity with `uv run python scripts/verify_plan_snapshot.py`.

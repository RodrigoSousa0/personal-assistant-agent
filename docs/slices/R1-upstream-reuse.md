# R1 — reuse bounded Hermes and Odysseus mechanisms

Base: `218faae8ce76dd725d7eeb936c88e8bbb31ba7ea`. Branch: `slice/reuse-hermes-odysseus`.
User requested actual source review and copying suitable upstream code; after discussing licensing,
he explicitly allowed Odysseus copying and said this project will not be distributed.

## Outcome and boundaries

Reuse small mechanisms in the existing architecture, with pinned provenance and full notices:

- Odysseus `src/context_budget.py` reserve/window arithmetic, adapted behind a strict explicit
  local prompt budget. Existing triage keeps conservative UTF-8 estimates and 6144 input /1024
  output /1024 safety within8192. Use the same output reserve at generation, so admission and
  generation cannot drift. Do not import auto-budget settings, provider discovery or retries.
- Hermes `agent/skill_utils.py` description summaries and `tools/skills_tool_dedup.py` content
  digest repeat suppression, adapted into an owner/episode-scoped read-only skill context.
  A trusted caller supplies immutable pinned assets; summaries precede selected bodies. This is
  a tested D7 loading primitive, not an active registry, candidate promotion or learned behavior.

Allowed changes: new `src/pa/agents/context_budget.py`, `src/pa/skills/` and focused tests;
triage admission/output-cap imports; `THIRD_PARTY_NOTICES.md`, `licenses/`, `docs/upstream-reuse.md`,
this brief and the delivery ledger. No new dependencies, shared-schema/migration/core-model changes,
action policy, secrets/settings, model profiles, provider APIs, hidden gold or Andrei-owned packages.

## Acceptance

1. Given the measured8192 profile, input6144 + output1024 + safety1024 fits exactly; smaller
   explicit caps are respected. Unknown/invalid/boolean profile values and impossible output
   reservations fail; no automatic enlargement from provider metadata.
2. Given existing triage fixtures, admission and model output use the same profile and all
   existing multibyte/repair/trim/refusal regressions remain green.
3. Given a trusted owner and pinned skill assets, the index contains bounded metadata only;
   one selected body is returned in full, a repeat returns an explicit unchanged view, and
   resetting after a context rebuild returns the full body again. Admission acknowledges only the
   exact full body in the current instance/generation; stale or cross-context views are rejected.
   There is no global cache.
4. Given another owner, wrong digest, duplicate ID, oversized asset/index or missing ID, the
   loader fails explicitly without leaking other-owner bodies. No scanner, YAML, installer,
   filesystem traversal, model call or executable skill/plugin loading is included.
5. Upstream source commits, source ranges, local changes and exact license texts accompany
   reused portions. Upstream tests are source evidence; local tests establish local behavior.

## Checks and handoff

Write focused tests first and observe missing-module failures; implement to those tests. Run
focused tests, ruff, formatter, pyright and the full offline suite with the locked environment.
No local-model suite is needed: no prompt text/model/provider change or model call is introduced.
Read-only independent source and patch reviews precede integration. Preserve the existing
synthetic milestone and Rodrigo-only work boundary. This slice does not complete D4/D5/D7 or
establish runtime, live-source or empirical improvement claims.

## R1 verification — 23 October 2026

- Source pins: Hermes `bf0203a794a07aac3ff764972ab9087baa4e4f4e`; Odysseus
  `01566b158e627748f70ac402571f2f78241fb6f9`. Scoped source inspection, not upstream runtime validation.
- Red evidence: new modules absent initially; a subsequent regression demonstrated premature
  dedup after a nonadmitted read, and a further regression demonstrated stale/other-context
  admission. Both were fixed before final checks.
- Focused integration selection passed 57 tests before three additional skill regressions were added.
- Final branch: `uv run --offline ruff check .` clean; formatter reports102 files already formatted;
  `uv run --offline pyright` reports0 errors/warnings; `uv run --offline pytest -q --tb=short`
  reports **642 passed, 1 skipped, 4 deselected in83.76s**. Skip is POSIX permission bits on Windows;
  deselected tests are local-model tests. No prompt/model/provider change required a new GPU run.
- Initial sandbox runs could not create pytest's default temporary directory; integration then
  stalled under that restricted environment. The final run used an isolated locked environment
  and standard approved execution with the project's offline guards; it passed. Earlier failures
  were not counted as passing evidence and no test guard was weakened.
- Independent source and patch reviews: no remaining material findings. Skill epoch/context IDs
  reject stale acknowledgements; budgets retain the measured8k profile. Both full license files
  match the pinned upstream bytes; adapted-file hashes are recorded after final formatting.
- The skill loader is a D7 loading primitive only: future active-registry/planner wiring,
  independent candidate validation, activation/rollback and measured usefulness remain open.

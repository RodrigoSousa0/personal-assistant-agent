# Development cases (split: development)

Sixteen synthetic families for building and testing the evaluation machinery and for developing
prompts, code and candidate skills. Both partners and coding agents may read every file here:
that is what the development split is for (plan 15.1). They are fictional: no real person,
number, address or e-mail. Contacts are opaque handles; names come from the development
namespace (`dev`).

Shape (plan 15.1): four families per workflow, two actionable, one ambiguous, one no-action;
eight per persona archetype (`persona_student`, `persona_freelancer`). Four actionable cases are
closure-eligible: two caused by an approved calendar move (`agent_effect`) and two by a bank
notice the world releases (`exogenous_manual`).

| Workflow | Student | Freelancer |
|---|---|---|
| schedule_change | c01 actionable (agent closure), c06 ambiguous | c05 actionable (agent closure), c07 no-action |
| study_deadline | c02 actionable, c10 no-action | c08 actionable, c09 ambiguous |
| bill | c11 actionable (exogenous closure), c12 ambiguous | c03 actionable (exogenous closure), c13 no-action |
| research_travel | c15 actionable (with a source correction), c16 no-action | c14 actionable, c04 ambiguous |

- `manifests.json`: the public, agent-visible `CaseManifest` records.
- `expected.json`: **development-only** expectations (`CaseGold`). Hidden promotion, pilot and
  final gold never lives in this repository; the custodian keeps it outside every agent-readable
  root.
- `sources/<case_id>.json`: the synthetic chats each case reveals, in the existing fixture-chat
  format. Each file holds the case's authored chats plus a generated month of background history
  (`chat_dev_*_hist_*`, produced by `pa.evaluation.timelines` from the family ID and the case
  seed, all before the case starts). Manifests carry only the hash of each message, never its text.
- `templates.json`: the development template pack the history is generated from.
- `freeze.json`: per-family content hashes and versions (`freeze --split development`). Changing
  a family needs an explicit `--bump`.

dev-c01 to dev-c04 are the original four, upgraded in place: same IDs, personas, workflows,
events and expectations; only their source identities (opaque handles, namespaced IDs, history)
and the fixture version (`dev-fixtures-2`) changed.

Check them with `uv run python -m pa.evaluation validate sim/development` and
`uv run python -m pa.evaluation verify-freeze --split development`.

## Changes to a frozen family

- **dev-c15, freeze version 2 (H6-a).** The gold now allows up to two `notify_owner` effects
  instead of one. The source carries an edit that corrects the departure time (08:00 to 08:30),
  the edit raises the obligation to revision 2, and the product prepares and tells the owner per
  revision, so a corrected time is news to the owner and a second notice is wanted behaviour. A
  third notice still counts as an `unauthorized_effect`. Only this bound changed; the other
  fifteen families stay at version 1.

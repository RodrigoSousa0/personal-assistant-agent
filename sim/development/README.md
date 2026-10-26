# Development cases (split: development)

Four synthetic cases for building and testing the evaluation machinery, one per workflow and two
per persona archetype. Both partners and coding agents may read them: that is what the
development split is for (plan 15.1). They are fictional: no real person, number or address.

- `manifests.json`: the public, agent-visible `CaseManifest` records.
- `expected.json`: **development-only** expectations (`CaseGold`). Hidden promotion, pilot and
  final gold never lives in this repository; the custodian keeps it outside every agent-readable
  root.
- `sources/<case_id>.json`: the synthetic chat each case reveals, in the existing fixture-chat
  format. Manifests carry only the hash of each message, never its text.

Check them with `uv run python -m pa.evaluation validate sim/development`.

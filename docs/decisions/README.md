# Decision records

One file per decision, named after the architecture decision it adds or amends (`AD-NN-*.md`).
Each record names the plan sections it implements and the code and tests that carry it. A later
plan change can then see which decision it overturns. Status is one of `proposed`, `adopted` or
`superseded by AD-NN`. The machine-checked map from plan to code is
[`docs/delivery/traceability.toml`](../delivery/traceability.toml).

| Decision | Status | Summary |
|---|---|---|
| [AD-25](AD-25-learned-workflows.md) | adopted by Rodrigo 26 Oct 2026, not implemented | learned browser workflows stored as data and run by fixed code |

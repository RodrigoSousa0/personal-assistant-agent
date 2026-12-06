# Documentation index

Read in this order. The project overview and quick start are in the [root README](../README.md).

| Doc | What it is for |
|---|---|
| [setup.md](setup.md) | From a fresh clone to a running assistant on Windows 11, with your own accounts. |
| [operations.md](operations.md) | Run, update, back up and troubleshoot a running John AI. |
| [demo.md](demo.md) | The defence walk-through, and the offline replays behind it. |
| [limitations.md](limitations.md) | The 25 October feature ledger; current limits are in the release notes and status. |
| [delivery/status.md](delivery/status.md) | The dated package and slice ledger: what was built, on which commit, with which evidence. |
| [delivery/final-acceptance.md](delivery/final-acceptance.md) | The owner's final acceptance run on the real setup (6 December 2026). |
| [delivery/architecture-audit-2026-12-06.md](delivery/architecture-audit-2026-12-06.md) | The architecture audit made before the delivery. |
| Release notes: [v2](release-v2.md), [v1.1](release-v1.1.md), [v1](release-v1.md) | What changed per version, the audits behind it and the known limits. |
| [decisions/](decisions/README.md) | Decision records AD-25 to AD-43 that add to or amend the plan's architecture. |
| [plan/](plan/README.md) | The checksummed shared plan: requirements, architecture, development plan, backlog. |
| [probes/results.md](probes/results.md) | Measured runtime evidence for the local model (context limits, thinking, tokens). |
| [archive/](archive/) and [delivery/archive/](delivery/archive/) | Historical working files: superseded plans, audits, handoffs and design galleries. |

## Reference

- [delivery/traceability.toml](delivery/traceability.toml): the machine-checked map from plan tasks
  to code and tests.
- [slices/](slices/): one brief and report per implemented slice ([TEMPLATE.md](slices/TEMPLATE.md)).
- [evaluation/authoring-kit.md](evaluation/authoring-kit.md): how the gold custodian authors the
  hidden evaluation splits.
- [agents/](agents/): instructions for the coding agents ([orchestrator-kickoff.md](agents/orchestrator-kickoff.md),
  [lessons.md](agents/lessons.md)).
- [upstream-reuse.md](upstream-reuse.md) and [upstream-provenance.toml](upstream-provenance.toml):
  code reused from upstream projects, with versions and licences.
- [john-ai-explained-2026-11-29.html](john-ai-explained-2026-11-29.html) (and the PDF): a
  plain-language explainer of John AI as of 29 November 2026.
- Design history: [delivery/john-cli-design.md](delivery/john-cli-design.md) and
  [delivery/john-cli-design-v2.md](delivery/john-cli-design-v2.md) (terminal),
  [delivery/deep-review-2026-11-18.md](delivery/deep-review-2026-11-18.md) and the comparisons
  with Hermes and OpenClaw in `delivery/`.

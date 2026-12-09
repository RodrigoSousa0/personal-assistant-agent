# Documentation index

## Read first

1. [genai-project-report-rodrigo-eloi-de-sousa-andrei-rares-dobrescu.pdf](genai-project-report-rodrigo-eloi-de-sousa-andrei-rares-dobrescu.pdf) ([HTML](genai-project-report-rodrigo-eloi-de-sousa-andrei-rares-dobrescu.html)): the
   report for version 2.5.0.
2. The [root README](../README.md): what John AI is, the evidence, and the quick start.
3. [setup.md](setup.md): from a fresh clone to a running assistant on Windows 11, with your own
   accounts.
4. [demo.md](demo.md): the defence walk-through, and the offline replays behind it.

## The rest

| Doc | What it is for |
|---|---|
| [john-ai-implementation-v2.5.0.pdf](john-ai-implementation-v2.5.0.pdf) ([HTML](john-ai-implementation-v2.5.0.html)) | How 2.5.0 is built, section by section. |
| [delivery/release-2.5.0.md](delivery/release-2.5.0.md) | What is new in 2.5.0, its evidence and known limits; older notes: [release-v2.md](release-v2.md). |
| [operations.md](operations.md) | Run, update, back up and troubleshoot a running John AI. |
| [limitations.md](limitations.md) | The 25 October feature ledger; current limits are in the release notes and status. |
| [delivery/status.md](delivery/status.md) | The dated package and slice ledger: what was built, on which commit, with which evidence. |
| [delivery/final-acceptance.md](delivery/final-acceptance.md) | The owner's final acceptance run on the real setup (6 December 2026). |
| [delivery/architecture-audit-2026-12-06.md](delivery/architecture-audit-2026-12-06.md) | The architecture audit made before the delivery. |
| [delivery/](delivery/) | Delivery working docs: the CLI design ([john-cli-design-v2.md](delivery/john-cli-design-v2.md)), the D4 and D5 plans, and the clean-install run on a fresh cloud machine ([clean-install-cloud-2026-12-08.md](delivery/clean-install-cloud-2026-12-08.md)). |
| [decisions/](decisions/README.md) | Decision records AD-25 to AD-43 that add to or amend the plan's architecture. |
| [plan/](plan/README.md) | The checksummed shared plan: requirements, architecture, development plan, backlog. |
| [probes/results.md](probes/results.md) | Measured runtime evidence for the local model (context limits, thinking, tokens). |
| [delivery/traceability.toml](delivery/traceability.toml) | The machine-checked map from plan tasks to code and tests. |
| [slices/](slices/) | One brief and report per implemented slice ([TEMPLATE.md](slices/TEMPLATE.md)). |
| [evaluation/authoring-kit.md](evaluation/authoring-kit.md) | How the gold custodian authors the hidden evaluation splits. |
| [agents/](agents/) | Instructions for the coding agents ([orchestrator-kickoff.md](agents/orchestrator-kickoff.md), [lessons.md](agents/lessons.md)). |
| [upstream-reuse.md](upstream-reuse.md), [upstream-provenance.toml](upstream-provenance.toml) | Code reused from upstream projects, with versions and licences. |

**Archive:** [archive/](archive/) and [delivery/archive/](delivery/archive/) hold historical working
notes (v1 and v1.1 release notes, handoffs, superseded plans, reviews, comparisons and design
galleries); they are kept for history and are not needed to grade 2.5.0.

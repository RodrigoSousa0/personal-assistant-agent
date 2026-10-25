# Complete planning bundle

Imported 24 October; full inventory/checksums refreshed 25 October 2026: every Markdown note in the BigBrain project folder, including its working notes, plus the full D1-D11 implementation backlog. No runtime data or hidden evaluation gold is included.

On 25 October, all 13 current source hashes and all repository checksums were reverified;
the inventory exactly matches the project folder plus its backlog. Repository entry points
include development-plan 24.9–24.10 and architecture AD-22.

Current implementation evidence is in [delivery status](../delivery/status.md). These design snapshots include historical decisions and proposals; later dated decisions and development-plan section 24 govern conflicts.

| Repository document | Original BigBrain source |
|---|---|
| [genai-assistant-research-and-evaluation-2026-10-14](supporting/genai-assistant-research-and-evaluation-2026-10-14.md) | `30-projects/genai-connected-life-assistant/genai-assistant-research-and-evaluation-2026-10-14.md` |
| [genai-concept-research-prompt](supporting/genai-concept-research-prompt.md) | `30-projects/genai-connected-life-assistant/genai-concept-research-prompt.md` |
| [architecture](architecture.md) | `30-projects/genai-connected-life-assistant/genai-connected-life-assistant-architecture.md` |
| [requirements](requirements.md) | `30-projects/genai-connected-life-assistant/genai-connected-life-assistant-prd.md` |
| [genai-connected-life-assistant](supporting/genai-connected-life-assistant.md) | `30-projects/genai-connected-life-assistant/genai-connected-life-assistant.md` |
| [development-plan](development-plan.md) | `30-projects/genai-connected-life-assistant/personal-assistant-agent-development-plan.md` |
| [personal-assistant-github-repository](supporting/personal-assistant-github-repository.md) | `30-projects/genai-connected-life-assistant/personal-assistant-github-repository.md` |
| [genai-plan-adversarial-review-2026-10-22](supporting/genai-plan-adversarial-review-2026-10-22.md) | `30-projects/genai-connected-life-assistant/working-notes/genai-plan-adversarial-review-2026-10-22.md` |
| [genai-proposal-gap-review-2026-10-14](supporting/genai-proposal-gap-review-2026-10-14.md) | `30-projects/genai-connected-life-assistant/working-notes/genai-proposal-gap-review-2026-10-14.md` |
| [personal-assistant-hermes-source-review-2026-10-16](supporting/personal-assistant-hermes-source-review-2026-10-16.md) | `30-projects/genai-connected-life-assistant/working-notes/personal-assistant-hermes-source-review-2026-10-16.md` |
| [personal-assistant-personal-skills-review-2026-10-23](supporting/personal-assistant-personal-skills-review-2026-10-23.md) | `30-projects/genai-connected-life-assistant/working-notes/personal-assistant-personal-skills-review-2026-10-23.md` |
| [personal-assistant-upstream-reuse-2026-10-23](supporting/personal-assistant-upstream-reuse-2026-10-23.md) | `30-projects/genai-connected-life-assistant/working-notes/personal-assistant-upstream-reuse-2026-10-23.md` |
| [implementation-backlog](implementation-backlog.md) | `_bmad-output/implementation-artifacts/personal-assistant-2026-10-19/implementation-backlog.md` |

## Using this without BigBrain

Read the development plan, requirements, architecture and backlog first. The supporting notes preserve review rationale, teacher/submission distinctions, risks, upstream reuse decisions and the project hub. `[[wiki-links]]` to imported notes can be resolved by matching their filename in the table above. References to general BigBrain concepts or source papers outside this project are background references, not missing implementation task cards. External primary-source URLs are preserved.

Verify every imported document with `uv run python scripts/verify_plan_snapshot.py`. The manifest records original-source and repository checksums separately. Refresh the whole manifest after an agreed source-plan change; keep implementation status separate from authored requirements.

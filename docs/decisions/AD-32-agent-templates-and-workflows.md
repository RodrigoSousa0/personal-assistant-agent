# AD-32: Agent templates only where they are needed

- **Status:** adopted in narrowed form, 2 November 2026.
  - Rodrigo proposed the idea: "the model should have agent templates and workflows in md files for most of its tasks", for example for WhatsApp and context sources, and for managing the context database.
  - He then narrowed it: "Only use the templates idea if necessary".
  - The first draft of this record proposed a workflow runner, moving every role into files, and a librarian agent. That draft is withdrawn. This record keeps only what is needed.
- **Builds on:** AD-30 §3 (the `john.agent.md` format) and the AGENTS.md rule "Guide the model with templates, not with code".
- **Note (18 Nov 2026):** [AD-35](AD-35-learned-workflows-for-every-action.md), adopted on 30 Nov 2026,
  amends §3 for learned action workflows only. They get a code-owned runner over typed steps that
  code distils from an executed owner turn. The worker's own step order stays in code as §3 says,
  and step sequences the model follows across turns stay text skills.

## Decision

1. **New model prompts go in templates.** A model role that needs *new* guidance text puts it in a template:
   - the file is `src/pa/agents/templates/<name>.agent.md`;
   - it uses the existing format and loader (`pa.agents.agent_template`);
   - the role card pins the content hash;
   - a tool-free role writes `tools: none`.

   This applies now to:
   - **`digest.agent.md`**: the AD-31 digest step (D3.21) that turns a processed chat window into typed items;
   - **the morning briefing**, when that slice comes.

   It follows the existing rule, so it adds no new mechanism.
2. **Existing prompts stay where they are.** The prompts of triage, specialist and orchestrator, labeller and skill author stay in their modules. Moving them would add risk to the evaluation freeze (`pa.evaluation.sut_freeze`) and change nothing the model sees. A role is moved into a file only when its wording has to change anyway, for example the specialist merge before the pilot.
3. **No workflow files and no workflow runner.** The order of steps stays in code (the worker and `ops/prepare`). A step sequence that the owner or the chat agent needs to follow across turns, such as "getting to know you", is written as a text chat skill (`SKILL.md`), the mechanism AD-30 already has.
4. **No librarian agent for now.** Duplicates are handled in code, without a model:
   - the D3.21 digest de-duplicates by kind and key when it writes;
   - erasure and retention clean up after themselves.

   A model-run curator is reconsidered only if the chat pack is measured to waste its budget on duplicate or contradicting items. That measurement would be done on the laptop and recorded in `docs/probes/`.

## Why

- A template is worth having where a model needs prose guidance that Rodrigo and Andrei should be able to read and tune.
- A runner, a registry and a curator would add code, tests and failure modes, three weeks before the pilot, for problems that have not been observed.

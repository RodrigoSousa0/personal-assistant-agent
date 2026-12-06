# Learned workflows for every action: Hermes and the research (18 November 2026)

Research behind [AD-35](../../decisions/AD-35-learned-workflows-for-every-action.md). Rodrigo asked on
18 November 2026 for learned workflows that cover every kind of action, not only websites, and
for a comparison with Hermes Agent. This note says what Hermes does, what the papers measured, and
what John takes from each.

**Method.** Web research only, read-only, on 18 November 2026. Hermes: the official docs and the
GitHub repository at v0.23.2 (16 November 2026); `tools/skill_manager_tool.py` was read through a
summary, not line by line. Papers: abstracts and search summaries, not full texts. The integration
owner re-checked these against their primary pages: Hermes `skills.write_approval` defaults to
false, skills may ship scripts, the three disclosure levels, the curator's 14 and 30 days, its
never-delete rule and its ledger; SkillsBench's curated-skill gain and the no-benefit result for
self-generated skills. **[unverified]** marks the rest of what could not be confirmed.

## 1. Hermes Agent (Nous Research, MIT)

| Question | What Hermes does | Source |
|---|---|---|
| When is a skill made? | The model decides. The system prompt asks it to save a non-trivial workflow: a multi-step procedure worth repeating, a working path found after errors, or an approach the user corrected. A background review can also fork after a turn (it can run on a cheaper model) and write a skill or a memory entry. The user can author one with `/learn`. The "5+ tool calls" rule quoted in blogs is not in the official docs **[unverified]** | [skills docs](https://hermes-agent.nousresearch.com/docs/user-guide/features/skills), [memory docs](https://hermes-agent.nousresearch.com/docs/user-guide/features/memory) |
| Is there a review? | Off by default: `skills.write_approval: false` ("write freely"). When on, writes are staged and the user runs `/skills approve` or `/skills reject` | skills docs |
| What is a skill? | A directory with `SKILL.md` (agentskills.io frontmatter, body: when to use, procedure, pitfalls, verification) and optional `references/`, `templates/`, `scripts/`, `assets/`. Scripts are run later by the agent's terminal or code tools | skills docs, [skill_manager_tool.py](https://github.com/NousResearch/hermes-agent/blob/main/tools/skill_manager_tool.py) |
| Which actions? | Any. A skill is a procedure document, optionally gated by the toolsets it needs. Nothing limits it to the web | skills docs |
| How is it found? | Progressive disclosure: an index of name, description and category (about 3k tokens), then `skill_view(name)` for the body, then single reference files. The model picks from the index; there is no vector search. The user can also call `/skill-name` | skills docs |
| How is it improved? | The model patches or rewrites it with `skill_manage` (create, patch, edit, delete, write_file, remove_file), in a turn or in the background review. There is no test before use | skill_manager_tool.py |
| How is it retired? | A curator runs after 7 days with 2 idle hours. Agent-created skills unused for 14 days are stale and for 30 days are archived. It never deletes (only `hermes curator purge` does). Pin protects a skill from deletion; lock stops all agent edits. An optional model pass merges or patches. Snapshots come before that pass, and every mutation goes into an append-only ledger that is "telemetry, never a gate" | [curator docs](https://hermes-agent.nousresearch.com/docs/user-guide/features/curator) |
| Memory around it | `MEMORY.md` (2,200 characters) and `USER.md` (1,375 characters), frozen into the prompt per session; session search over SQLite FTS5; optional external providers (Honcho and others) | memory docs |
| Safety | Dangerous-command approval (an auxiliary model rates flagged commands in the default `smart` mode, a hard blocklist, user deny globs); container back-ends skip the command check because the container is the boundary. Hub skills are scanned (Skills Guard) and pinned by hash in `lock.json`. A skill declares no capability, so the agent's toolset and the approval layer are the only limits | [security docs](https://hermes-agent.nousresearch.com/docs/user-guide/security) |
| Small models | No official benchmark found. Community reviews say small models misjudge what is worth learning **[unverified]** | search summaries |

**Criticism found.** The same agent authors, runs and judges its own skills; transient failures
were once saved as lessons; memory synthesis could weaken an explicit constraint; skill hoarding
is reported anecdotally (the curator is the answer). Source: a community write-up citing Hermes
issues #25833, #6051 and #17583 ([dev.to](https://dev.to/pvishalkeerthan/the-self-trust-problem-in-hermes-agents-skill-architecture-18bi)) **[unverified against the issues]**.

## 2. The research on learned procedures

| Work | Trigger | Representation | Check before reuse | Measured | ID |
|---|---|---|---|---|---|
| Agent Workflow Memory (AWM) | successful runs, judged by a model | natural-language workflows | model judge only | WebArena +51.1% relative; fewer steps | arXiv 2409.07429 |
| Agent Skill Induction (ASI) | successful episodes | programs over primitive actions | the skill is re-run before it joins the action space; the authors credit most of the gain to this check | +23.5% over a static agent, +11.3% over AWM text workflows, 10.7–15.3% fewer steps | arXiv 2504.06821 |
| WALT | per site feature | site features (search, filter) as validated tools, URLs over clicks | demonstrate, generate, validate | +20.5% on Online-Mind2Web over a tool-free baseline | arXiv 2510.01524 |
| SkillWeaver | site exploration | tested functions (APIs) | unit tests, practice | large gains on WebArena and real sites **[ID unverified]** | — |
| Memp | trajectories | steps or script abstractions; build, retrieve, update policies | — | memory built by a strong model still helps a weaker one | arXiv 2508.06433 |
| ReasoningBank | successes and failures, self-judged | strategy notes | — | gains on WebArena | arXiv 2509.25140 |
| LEGOMem | trajectories split into units | planning memory and execution memory | — | office actions (OfficeBench); smaller-model teams gain | arXiv 2510.04851 |
| Voyager, LATM, CREATOR, Alita | success or need | model-written code or tools | self-verification | gains, but they run model-written code | 2305.16291, 2305.17126, 2305.14318, 2505.20286 **[not re-read]** |

**When skills hurt.**

- **SkillsBench (arXiv 2602.12670, Feb 2026)** ran tasks with no skills, curated skills and
  self-generated skills. Curated skills gave +16.2 percentage points on average, but 16 of 84
  tasks got worse. Self-generated skills gave no average benefit. Focused skills of two or three
  modules beat exhaustive ones. Small models with curated skills can match larger models without
  them. Its tasks are terminal and containerised, so transfer is uncertain.
- **Large pools.** With a pool of about 34,000 skills, misleading retrievals pushed some open
  models below their no-skill baseline (arXiv 2604.04323) **[summary only]**.
- **Library governance (2026).** Several papers cap library size and retire skills on measured
  outcomes: trial, active and retired states, leave-one-out checks, typed merge and repair
  **[IDs and details unverified]**.
- **Success detection is the weak point.** AWM, ASI and ReasoningBank depend on a judge that
  can miss failures.
- **No study found** of a 4B-class model inducing its own skills.

**Security.**

- **CaMeL (arXiv 2503.18813)** takes control flow only from the trusted user request; untrusted
  data can fill values but never change which step runs. Provenance tags limit which data may
  reach which tool.
- **Design Patterns for Securing LLM Agents (arXiv 2506.08837)** names six patterns. The common
  rule: once an agent has read untrusted input, it must not be able to trigger a consequential
  action unchecked.
- **Memory poisoning.**
  - AgentPoison (NeurIPS 2024) plants triggers in an agent's memory.
  - MINJA (arXiv 2503.03704) injects through ordinary queries, with no direct access to memory.
  - Sanitising did poorly against plausible injected reasoning (arXiv 2601.05504).
  - **[summaries only]**
- **Skill poisoning (2026).** Payloads hidden in bundled scripts, attacks through skill metadata
  alone, and a registry study that found malicious skills among about 98,000. So a skill's
  description is an attack surface at retrieval time, not only its body **[summaries only]**.

**Product practice.**

- **Anthropic Agent Skills:** `SKILL.md` with progressive disclosure, authored by people, scripts
  allowed.
- **LangMem:** procedural memory as rewritten prompt instructions **[secondary sources]**.
- **Apple Shortcuts:** typed, parameterised actions that the owner reviews and runs without a
  model. Of the products surveyed, it is the closest to what John needs.

## 3. What John takes and what it leaves

**Take:**

- **Breadth.** Any owner action can become a workflow (Hermes).
- **Housekeeping.**
  - The progressive-disclosure index (Hermes, Anthropic Skills).
  - Archive rather than delete, with a pin (Hermes curator).
  - A ledger of every change (Hermes).
- **Executable, checkable steps with a check before reuse** (ASI, WALT). John's steps are typed
  calls to tools it already has, not code.
- **Control flow from the clean request, data only into typed slots** (CaMeL). This adds a
  quarantined chooser that picks among offered IDs, as the D5.6b labeller already does.
- **A small active library, few candidates shown to the model, and retirement on measured
  signals** (SkillsBench, the large-pool result, the 2026 governance work).

**Leave:**

- **The model deciding when to learn and writing the procedure as free text.** SkillsBench found
  no benefit from self-written skills, and AD-33 showed the 4B model drafting a skill from a
  plain "remember" in 3 of 3 runs.
- **Scripts in skills.** AGENTS.md forbids executing model output.
- **Writes without review.**
- **Model-rated command approval.**
- **Learning from turns that read third-party text** (MINJA, skill poisoning).

**Gap in the literature.** Most methods induce from a model-judged success. John induces from
something stronger:

- an owner-requested turn;
- that ran its tools;
- whose effects have `confirmed` receipts;
- and that the owner did not correct.

The owner then confirms the result: an Undo for reads, a tap for changes.

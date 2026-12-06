# AD-25 — Learned workflows: discover, distill, approve, replay, refine

- **Status:** adopted by Rodrigo on 26 October 2026. Implemented in fixture mode as D5.6a–f
  (replay, discovery and approval, honing and curator, navigation, workflow memory, ladder
  wiring), on `main` since v1.0.0; see `docs/delivery/traceability.toml`. No live site is
  admitted yet (D5.4 and the owner's public-site check). Generalised by
  [AD-35](AD-35-learned-workflows-for-every-action.md) (design adopted 30 Nov 2026, built before the 6 Dec delivery): a learned
  workflow for every owner action, of which this record's web workflows are one step kind.
- **Amends:** AD-20/AD-21 and the AGENTS.md rule that skills never add tools, now worded as:
  *learned workflows add no capability beyond a fixed, code-owned interpreter, and every new
  host, outbound field or effect step needs owner approval*. H-4 is unchanged at run time: the
  model chooses no URLs. Open search exists only in discovery that the owner starts, with
  queries built from typed fields.
- **Context:** [plan review, sections 9–10](../delivery/archive/plan-review-2026-10-26.md). The idea is
  close to Hermes Agent's skills learned from experience, adapted to this project's trust model.

**AD-30 / AD-31 note (2 November 2026).** Nothing above changes. Two things around it do. Chat
reaches a learned workflow only through the core `flight_search` tool of the AD-30 chat agent
(AD-30 section 11.8); the model still chooses no URL and no site. The workflow approvals in point 4
(hosts, path templates, outbound fields, effect steps) are not the calendar rule: AD-30's direct
owner-chat calendar writes do not extend to workflows. And AD-30 section 6 adds read-only web search
to chat (`web_search`, `web_read(n)`), which is separate from the owner-started discovery described
here; the "open search only in discovery" sentence in the Amends line refers to workflow discovery.

**Refined by [AD-26](AD-26-retrieval-and-workflow-memory.md):** workflows are found by retrieval
from a `workflow` corpus (Agent Workflow Memory), prefer URL routes over click sequences (WALT),
are read by a quarantined extractor so page text never changes control flow (CaMeL), and are
honed on snapshots before approval (SkillWeaver). Backlog items D5.6a–c.

## Decision

1. **A workflow is data.** It is a versioned record of steps from a closed list. Each workflow
   belongs to one owner, one task family and one site. The steps are:

   - `goto(host, path_template)`
   - `fill(locators, input_field)`
   - `select(locators, input_field | constant)`
   - `click(locators)`
   - `wait_for(postcondition)`
   - `extract_list(container, field -> locators, record_type)`
   - `assert(postcondition)`
   - `use(sub_workflow)`
   - `stop_before_effect(kind)`

   Inputs are typed task records, such as `FlightSearch`. Outputs are validated typed records,
   such as `FlightOption`.
2. **Cheapest first.** Each request tries these in order:
   1. replay an approved workflow;
   2. reuse a related workflow with new parameters;
   3. a source the owner registered;
   4. an owner demonstration;
   5. discovery.

   Each request records which rung served it and what it cost.
3. **Discovery records; it does not write.**
   - It runs in a separate read-only browser profile and submits nothing.
   - Code builds the search queries from typed fields.
   - It records an action trace, which code compresses.
   - The model only labels fields and records, in small structured calls with thinking off and
     inside the episode budget.
   - The result is an inactive candidate.
4. **Approval follows risk.** The owner approves the hosts, path templates, outbound fields and
   effect steps. Locator fixes and read-only fixes may activate under the existing standing
   policy for non-effect changes (AD-21).
5. **Replay makes no model calls.** For each step, code tries the ordered locators, then
   extracts the records and validates them. The model is called only on a failure. It then sees
   only the changed region of a pruned accessibility snapshot.
6. **Refinement is driven by signals and batched.**
   - **Signals:** a fallback locator was used, a step failed, the owner kept choosing a
     lower-ranked option, or cost went up.
   - **Review:** signals merge into one review per workflow, following the D7.2 learning design.
   - **Activation:** every new version must pass replays on stored snapshots first.
   - **Curator:** a code-owned job merges duplicates, retires unused workflows and runs read-only
     health checks.
7. **Code ranks results.** Preferences stay temporal facts, and code ranks results by them.
   Observations are cached briefly, keyed by the hash of the typed request.
8. **Never:**
   - payment;
   - a model-chosen URL at run time;
   - generated code;
   - free-text instructions inside a workflow;
   - self-activation of a version that can cause an effect.

## Consequences

- The closed step list keeps the security boundary in code. The cost: unusual sites (CAPTCHA,
  bot walls, complex single-page apps) fail, and the task falls back to the owner.
- Development and evaluation use only synthetic local sites. Live sites need a separate gate
  (D5.4). The live search provider and its key are owner steps.
- **Evidence:** cost and success on the first run versus the nth run, measured on three
  synthetic sites, one of which goes through a scripted layout change.

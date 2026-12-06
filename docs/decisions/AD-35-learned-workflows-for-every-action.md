# AD-35: A learned workflow for every new owner action

- **Status:** direction adopted by Rodrigo, 18 November 2026. Reviewed and updated on 30
  November 2026 against what was built since (AD-36 to AD-38, H1b, H5a, H6): section 11 takes
  precedence over earlier sections where they differ. **Design adopted by Rodrigo on 30 November
  2026 as recommended:** Q1 as revised in section 11.1, Q2 (a draft from the first occurrence) and
  Q3 changed by Rodrigo the same day: **everything is built before the 6 December delivery**
  (section 11.8). **Built 30 November to 1 December 2026** as D7.6a, D7.6b, D7.6c (with D7.6d
  folded in), D7.6e and the wiring D7.6w, each reviewed with a security pass, offline-tested and
  checked on the local model; released in v2.0.0 (`docs/release-v2.md`). The fix-draft path of
  D7.6e and the correction from an undone confirmed write are not live yet (traceability gaps).
- **Owner request (Rodrigo, 18 Nov 2026):** "Learned workflows should not be just for websites
  but for every type of action the user requests. John should create a workflow for every new
  action the user requests, like find this, do that etc." and "Compare with hermes, do more
  research and update the docs, dont change code".
- **Generalises:** [AD-25](AD-25-learned-workflows.md) and [AD-26](AD-26-retrieval-and-workflow-memory.md).
  A web workflow becomes one step kind that an action workflow can use; its interpreter, discovery
  and approval are unchanged.
- **Amends (adopted 30 Nov 2026):**
  - [AD-32](AD-32-agent-templates-and-workflows.md) §3 ("no workflow runner"), for learned action
    workflows only.
  - The [AD-33](AD-33-john-learns-skills-and-workflows.md) boundary "the learner neither drafts,
    stores nor activates a workflow". Text skills keep AD-33's rule of 3 or more turns.
  - The AGENTS.md rule "skills never add tools", reworded in section 10.
  - H-3 keeps its wording: still no jobs and no schedules.
- **Evidence:**
  - [Research note, 18 Nov 2026](../delivery/archive/learned-workflows-research-2026-11-18.md): Hermes
    Agent v0.23.2 and the papers on learned procedures.
  - The plan review of the same day, summarised in section 8.

## 1. Why

Today John learns three kinds of thing, and none of them covers "do that again":

- **Web read workflows** (AD-25, AD-26, D5.6a–f). They cover one family (flights), use closed
  browser steps, and have typed `FlightSearch` input and `FlightOption` output.
- **Text-only chat skills** (AD-33). They are learned after 3 or more similar owner turns. They
  are guidance the model may read; nothing runs.
- **D7 procedures.** These are typed parameters for the code-owned schedule repair, in one studied
  family.

Each owner request is solved from scratch by the chat agent's tool loop. Examples:

- "find the landlord's mail about the deposit";
- "move the dentist to next Friday";
- "what is on Thursday, and add a study block after my last class".

The 4B model plans the same tool sequence again each time. That spends up to 8 calls of the
episode budget, and the plan can differ from one time to the next.

Hermes answers this by letting the model write a `SKILL.md` after any non-trivial task. Its
breadth is right: any action can be learned. Its authoring is the wrong part to copy for a 4B model
(section 2).

## 2. What the research says

Details and sources are in the research note.

- **Hermes Agent** (v0.23.2, 16 Nov 2026):
  - The model decides when to save a skill: a multi-step task, a path found after errors, or an
    approach the user corrected.
  - A skill is `SKILL.md` text plus optional scripts, for any action type.
  - Writes land without review by default (`skills.write_approval: false`).
  - The index uses progressive disclosure, at about 3k tokens.
  - The model patches skills, and nothing is tested before use.
  - A curator archives agent-created skills unused for 14 and 30 days and never deletes. It has
    pin, lock and a ledger.
  - No skill declares a capability.
- **Gains come from steps that can be checked and run.**
  - ASI (arXiv 2504.06821) re-runs an induced skill before admitting it. It scores +23.5% over a
    static agent and +11.3% over text workflows (AWM), with 10.7–15.3% fewer steps.
  - WALT (arXiv 2510.01524) validates each learned tool.
- **Self-written text skills do not help on average.**
  - SkillsBench (arXiv 2602.12670): curated skills +16.2 percentage points; self-generated skills
    no average benefit; skills of two or three modules beat exhaustive ones; 16 of 84 tasks got
    worse.
  - AD-33's own evidence: the 4B model drafted a skill from a plain "remember" in 3 of 3 runs.
- **Memory built by a stronger process helps weaker models** (Memp, arXiv 2508.06433; LEGOMem,
  arXiv 2510.04851, on office actions).
- **Security.**
  - CaMeL (arXiv 2503.18813): control flow only from the trusted request.
  - arXiv 2506.08837: no consequential action after untrusted input without a check.
  - Poisoning through ordinary queries (MINJA, arXiv 2503.03704) and through skill metadata and
    scripts (2026 papers).

**Conclusion.** Copy Hermes' breadth (any action) and its housekeeping (index, archive instead of
delete, pin, ledger). Do not copy its authoring, where the model writes free text and scripts.
**Code writes the workflow from what actually ran, and checks it by running it again.**

## 3. Decision

### 3.1 An action workflow is data over the tools John already has

A workflow is a versioned record per owner and action family. It holds:

- a name;
- a "use when" line (model-written, guidance only, fenced);
- typed inputs;
- the steps;
- an effect class, `reads` or `changes`;
- its provenance (the source turn and its trace);
- a canonical payload hash.

The step list is closed:

| Step | What it does |
|---|---|
| `call(tool, args)` | One read tool the chat agent already has: `calendar_read`, `search`, `offers`, `web_search` (the query is built from typed inputs and constants and scrubbed as today), or a read tool of an enabled owner-added MCP server (AD-29) |
| `pick(step, by)` | The quarantined chooser. It is shown an earlier step's items as offered IDs with short code-rendered lines, and returns one offered ID, `none` or `ambiguous`. Thinking is off, it has no tools, and it gets one repair. These are the D5.6b labeller's rules. `ambiguous` asks the owner |
| `change(tool, args)` | One owner write tool the chat agent already has: `calendar_create`, `calendar_move`, `calendar_delete`, `task_create` or `task_update`. It takes exactly the path of the direct call (section 3.5) |
| `use(web_workflow)` | An approved AD-25 web workflow, through its existing entry (`offers` and the flight research). It adds no browser capability |
| `stop_before_effect(kind)` | Ends the run with a handoff line for anything that has no capability: sending to other people, booking, paying |

Arguments bind only in these ways:

- `input.<name>`: a typed slot whose type comes from the tool's own argument schema;
- `const`: a literal from the source run;
- `step<N>.<field>`: a typed field of an earlier step's result. ID fields are bound only through
  `pick`, so ID provenance holds.

The run returns typed results as one tool result, and the chat agent writes the reply as it does
today.

**Never in a workflow:**

- generated code or scripts;
- free-text instructions inside a step;
- a URL or recipient;
- a tool the chat agent does not have;
- a job or schedule;
- payment.

### 3.2 Every new action makes a draft

1. **Trace.** For every authenticated owner turn that called at least one tool, code records an
   action trace. It holds:
   - the tool IDs in order;
   - each argument's binding class;
   - the result types and outcomes.

   Values are kept only as long as the source message is kept. Each trace has `derived_from`
   edges and is erased with that message.
2. **Shape.** Code computes the action shape (the tool sequence plus the binding pattern) and its
   hash. A shape is **new** when two things hold:
   - no workflow of this owner has it, whether active, draft, stale or archived;
   - the owner has not removed one with it in the last 30 days.

   One shape makes one draft, however many times it is asked.
3. **Admission.** Code checks structure only:
   - the turn was answered;
   - no tool error or refusal;
   - every change has a `confirmed` receipt, and there is no `unknown`;
   - the owner did not correct or undo in the next turn, so the learner waits for the next turn
     or 10 minutes.
4. **Clean prefix.** Steps the model chose after the turn read third-party text are not learned.
   The draft keeps only the steps up to and including the first read that returned third-party
   text (CaMeL, MINJA). If nothing is left, no draft is made. So "find the landlord's mail" (one
   search) is learned. "Read Ana's message and add the event she names" is not learned, because
   the write came after the read; it keeps asking as AD-30 §5.2 says.
5. **Distil, in code, with no model.** Code classifies each argument:
   - a date, time or text argument whose value came from the owner's message becomes a typed
     input, which the model resolves again at run time;
   - an ID becomes a `pick` binding on the step that returned it;
   - any other literal becomes a constant.

   If code cannot classify an argument, one labeller call chooses `input` or `const` for it from
   offered choices. If that call fails too, the draft is dropped.
6. **Name.** One tool-free, thinking-off call writes the name and the "use when" line. It follows
   the AD-33 learner pattern, and code checks its structure. If it fails, the draft gets a
   code-made name from the tool IDs.
7. **Budget.**
   - At most 2 model calls per draft and 3 drafts a day.
   - Drafting runs in idle time under the model lock, after any waiting owner question.
   - The budget persists across restarts, as the D7.3 learner's does.
   - Unchanged input is never sent to the model twice.

Text skills keep AD-33's rule of 3 or more turns. A text skill is the model's paraphrase of what
was asked; a workflow is a copy of what ran, so one occurrence is enough.

### 3.3 Check before use

Before a draft can switch on, code replays it against its source run in a dry run:

- read steps run again, read-only;
- `pick` must choose the recorded ID from the recorded items;
- `change` steps are rendered to proposals and compared by payload hash with the recorded one.
  They are never dispatched.

A mismatch rejects the draft. The draft is stored and never retried. This is ASI's admission check
and the SkillWeaver honing idea, without generated code.

### 3.4 Switching it on (Q1)

**Recommended, following the AD-33 split:**

- **A `reads` workflow** switches on by itself once it passes the check. The owner gets a
  code-written notice, "⚙️ I learned a workflow: `<name>` — `<use when>`", followed by the steps
  and an Undo button. The Undo uses the AD-33 `ConfirmationBook` and lasts ten minutes; after
  that the owner uses `/workflows off|delete <name>`.
- **A `changes` workflow** needs one Switch on tap, bound to `(name, version, content_hash)`.
  This is the AD-33/D7 tap.

Nothing else activates a workflow. The worker, the agents and the idle step never import the tap
module.

**Alternative:** one tap for every workflow, which is AD-33's rule unchanged.

**Superseded on 30 Nov 2026 by section 11.1:** the `ConfirmationBook` taps above are now the
owner-bound holds of H1b, and in the app and the terminal a `changes` switch-on needs the typed app
confirmation code (AD-38 S2).

### 3.5 Using a workflow

- **Shown in the context pack.** A workflow section lists at most 3 active workflows, retrieved
  from the `workflow` corpus by the owner's message (the AD-26 hybrid lanes). Each entry gives the
  name, the "use when" line and the typed inputs; steps are not shown. A coverage line says, for
  example, "3 of 12 workflows shown".
- **One chat tool, `workflow(name, inputs)`.** The model decides whether to call it (AD-30: no
  routing on wording). Code checks:
  - the workflow is active and belongs to this owner;
  - the inputs validate;
  - dates are range-checked, with the DST check.

  Code then runs the steps. The reply ends with a code-written line, "Used workflow `<name>`
  v`<N>`".
- **A `change` step is the direct tool call, step by step.**
  - It runs directly only inside an authenticated owner chat turn (AD-30 §5.2).
  - It asks for the one-use confirmation if third-party text entered the turn or the run before
    it, or if it would delete an event with guests.
  - It counts against the per-turn and per-day limits.
  - It goes through `ActionProposal` and the receipt check. An `unknown` outcome stops the run and
    is never retried.

  A workflow never runs from the idle loop, a schedule or the worker. The worker's evaluated
  pipeline keeps exact approval.
- **Failure.** A failed step ends the run with its typed category. The chat agent may carry on
  with its normal tool loop in the same turn, inside the same budget, and code records a signal.
- **Cost.** The expected cost is 2 model calls (choose and fill the inputs, then write the reply),
  plus one per `pick`, instead of one call per tool round. This is measured, not assumed (section
  7).

### 3.6 The ladder, for any action (AD-25 §2 generalised)

1. Replay an active workflow.
2. A related workflow with new constants: the same shape becomes a new draft, and a `changes`
   draft is never switched on by itself.
3. A text skill or a source the owner registered.
4. An owner demonstration: the owner says what to do step by step in chat, and that turn's trace
   is the demonstration.
5. The chat agent's own tool loop. For actions this is discovery, and its trace feeds section 3.2.

### 3.7 Improving and retiring

- **Signals,** recorded by code:
  - a step failed;
  - `pick` returned `ambiguous`;
  - the owner corrected or undid something after a run;
  - an `unknown` receipt;
  - the owner did the same thing without the offered workflow;
  - cost went up.

  Signals merge into one review per workflow (the D7.2 design). A fix is a new version that goes
  through sections 3.3 and 3.4 again, and a `changes` version always needs the tap.
- **Curator,** in code, daily, reusing the D5.6c curator:
  - unused for 30 days, a workflow is stale and no longer listed to the model;
  - unused for 90 days, it is archived;
  - it never deletes, and the owner may pin a workflow;
  - at most 40 active workflows and 3 new drafts a day.

  Hermes uses 14 and 30 days; AD-25 used 90. These are unmeasured defaults.
- **Ledger.** Every draft, switch-on, Undo, version, archive and run outcome is a history row.
- **Erasure.** A workflow has `derived_from` edges to its source turn. Erasing those messages, or
  `/forget chat`, deletes the workflow and blanks its history text (the AD-33 §6 pattern).

## 4. Boundaries: what does not change

- **No new capability.** A workflow can do only what the chat agent can do in an owner turn,
  through the same checks. Sending to other people, booking and paying have no capability and stay
  out. A new capability is its own decision for Rodrigo and the integration owner.
- **H-3.** No model-facing capability creates jobs or schedules. Recurring chores ("every Monday,
  ...") are outside this decision; an owner-made schedule for a workflow would be its own decision.
- **H-4.** The model supplies no URL. A `web_search` step's query comes from typed inputs and
  constants, and `web_read(n)` works by number only.
- **Untrusted output.** Model output stays untrusted. The "use when" line is fenced guidance and
  never control flow. Nothing is executed.
- **Owner identity** comes from the transport. A third party writing "make this a workflow" is
  source text, and source text never reaches the learner.
- **Evaluation.** The chat agent stays outside B0–B3 and C0 (AD-30 §8). The `workflow` tool is not
  registered in promotion, pilot or final modes, and the freeze is unchanged.
- **The other two learned kinds stay as they are.** AD-25 web workflows keep their interpreter,
  discovery, honing and approval by hash. D7 procedures keep their catalog.

## 5. Hermes and John, side by side

| | Hermes Agent | John (AD-35) |
|---|---|---|
| Scope | any action | any action John has a tool for |
| Who decides to learn | the model, in a turn or in a background review | code: a new action shape in a clean, answered, confirmed owner turn |
| Who writes it | the model (free text, optional scripts) | code, from the trace; the model only names it, and labels an argument code cannot classify |
| Form | `SKILL.md` and files | typed steps over existing tools; no text the runner follows |
| Check before use | none | dry-run replay against the source run |
| Review | off by default | reads: on with an Undo (Q1); changes: one tap |
| Finding it | an index of about 3k tokens; the model picks | at most 3 retrieved entries in the context pack; the model picks |
| Running it | the model reads it and follows it | code runs it; the model fills the inputs and writes the reply |
| Capability limit | the toolset and command approval | no tool the chat agent lacks; each effect through the gateway |
| Third-party text | can shape a skill | steps chosen after it are never learned |
| Retiring it | 14 days stale, 30 archived, never deleted; pin, lock, ledger | 30 days stale, 90 archived, never deleted; pin, ledger, cap of 40 |
| Erasure | not described | deleted with its source messages |

## 6. Consequences and residual risk

- **A wrong constant** (for example, searching only Gmail) makes later answers narrower. Bounded
  by the check, the "Used workflow" line, the Undo, `/workflows` and the correction signal.
- **More drafts.** Learning from one occurrence makes more drafts than AD-33's rule of 3 turns.
  Bounded by the shape dedupe, 3 drafts a day, 40 active and the stale and archive steps.
- **The 4B model may pick the wrong workflow.** Bounded by 3 entries shown, typed inputs and
  `pick` asking when unsure. Measured in section 7.
- **The chooser sees third-party lines,** such as mail subjects, but chooses only among offered
  IDs. A run that read third-party text asks before any change.
- **A workflow with a step after a third-party read is never learned,** so "read X and do what it
  says" stays a fresh, confirmed turn every time. That is intended.
- **Not verified on the real model.** Offline tests prove the rules around it; the laptop measures
  the rest.

## 7. Evaluation (development, synthetic only)

- **Families:**
  - find a message;
  - find free time;
  - move an event;
  - add a study block after an event;
  - create a task from a request;
  - flight offers through `use`.
- **Measures, first run against the nth run:**
  - model calls, tokens and seconds;
  - success;
  - wrong-workflow rate;
  - drafts admitted and rejected.

  Each family is A/B tested, workflow against the plain tool loop. A family is enabled only if it
  does not regress (SkillsBench found that domains vary).
- **Failure cases:**
  - duplicate turn;
  - tainted turn;
  - replayed or foreign Undo;
  - erased source;
  - stale version;
  - wrong owner;
  - `unknown` receipt mid-run;
  - DST date input (25 Oct 2026).

## 8. Impact (plan review, 18 Nov 2026)

- **Touches:**
  - AGENTS.md "skills never add tools";
  - AD-25 (generalised), AD-32 §3 and the AD-33 boundaries;
  - the policy tests that encode the old rule: `tests/policy/test_workflow_boundaries.py`,
    `test_workflow_learning_boundaries.py`, `test_skill_boundaries.py` and
    `test_chat_boundaries.py`. These are extended on purpose, never loosened to pass;
  - new core records, a migration and role cards for the chooser and the namer. These belong to
    the integration owner.
- **Reuses:**
  - the workflow store's version and hash pattern, and approval by exact hash;
  - the `workflow` corpus and the curator;
  - the AD-33 notice, Undo and tap, and `ConfirmationBook`;
  - `guarded` tool arguments and the existing direct tool paths.
- **Stays web-only:**
  - the browser interpreter, locators, discovery, honing and trace analysis;
  - the `FlightSearch` and `FlightOption` schemas.
- **Unaffected:**
  - the gateway, receipts and verifiers;
  - the adapters;
  - the time, money and database rules;
  - the retrieval core.

## 9. Options, recommendation and open questions

| Option | Cost | Risk | 6 December delivery |
|---|---|---|---|
| A. Text procedures only: the AD-33 learner writes a text skill on the first occurrence | small | self-written skills gave no average benefit (SkillsBench); the 4B model drafts junk (AD-33); no fewer model calls; nothing becomes repeatable | fits, but adds little |
| **B. Typed action workflows (this record), in two phases** | phase 1 (reads): three slices; phase 2 (changes): two | moderate: new records, a migration and policy-test changes; the evaluated pipeline is untouched | phase 1 fits if started now; phase 2 after |
| C. Record only, build after 6 December | none now | none to the delivery | the report describes it as designed work |

**Recommendation: B.** Build phase 1 (reads) before 6 December only if Rodrigo confirms; otherwise
C for the build, with this record kept. **Updated 30 Nov 2026 (section 11.8): C for the build; B
stays the design.**

**Questions for Rodrigo** (answered on 30 Nov 2026: Q1 as revised in section 11.1, Q2 yes, Q3: build
everything before 6 December, section 11.8):

- **Q1, switching on.** Should a `reads` workflow switch on by itself with an Undo, while a
  `changes` workflow needs one tap (recommended)? Or should every workflow need a tap?
- **Q2, trigger.** Should a draft come from the first occurrence of each new action (recommended,
  and what "every new action" asks for)? Or only after 3 occurrences, as for text skills?
- **Q3, timing.** Should phase 1 (reads) be built before 6 December, with phase 2 after
  (recommended)? Or should everything wait until after the delivery?

## 10. Slices (after adoption) and wording to apply

**Slices**, under the D7 learned-procedure package (`docs/delivery/traceability.toml`):

- **D7.6a, contracts (integration owner).**
  - `ActionWorkflow`, `ActionStep` and `ActionTrace` records in `pa.core`.
  - A migration for workflows, traces, history and derivations.
  - The chooser and namer role cards.
  - The deliberate policy-test changes.
- **D7.6b, trace and draft.**
  - Trace recording, the shape hash and admission.
  - The clean-prefix rule and the code distiller.
  - The labeller and namer call in the idle step.
- **D7.6c, run and check (reads).**
  - The runner for `call`, `pick` and `use`.
  - The dry-run check.
  - The `workflow` chat tool and the context-pack section.
  - The notice with an Undo, and erasure.
- **D7.6d, changes.**
  - `change` steps through the direct tool paths.
  - The tap for `changes` workflows.
  - Limits per step.
- **D7.6e, upkeep.**
  - Signals and the review, the curator, pin.
  - `/workflows` and `john workflows`.
  - The evaluation families.
  - The D7 Switch-on notice says "procedure" instead of "workflow", so the word means one thing to
    the owner.

**AGENTS.md (after adoption).**

- Replace "skills never add tools" with:

  > "skills and learned workflows never add tools or capabilities: a learned workflow only
  > composes tools the owner's chat agent already has, and each step passes the same checks as a
  > direct call (AD-35)."
- Under the model-output rule, add:

  > "Learned action workflows are data run by a code-owned runner; code distils them from an
  > executed owner turn, never from model-written steps (AD-35)."

**BigBrain vault, then `plan-sync`.**

- **Architecture, AD-25 entry.** Add a note that AD-35 generalises learned workflows to any owner
  action. H-3 is unchanged.
- **FR-23 to FR-25.** Add:

  > "Action workflows (AD-35) are a separate scope: typed steps over existing tools, no
  > capability, excluded from intake selection and catalog hashes."
- **Development plan.** Add a new 24.x section, "Learned workflows for every action (AD-35), 18
  Nov 2026". It summarises sections 3–7 and states that B0–B3 and C0 are unchanged and frozen.

## 11. Review and update, 30 November 2026

The orchestrator reviewed this record against the code of `integration/teacher-improvements` at
`a9ec9b2`, after AD-36 (the app), AD-37 (tasks v2), AD-38 (one harness, three interfaces), H1b
(confirmations across interfaces), H5a and H5b (explain and forget) and H6 (evidence) had merged.
The trust model stands unchanged: code distils a workflow from what actually ran, the clean prefix
stops at the first third-party read, a dry run checks it before use, and no workflow adds a
capability. These points change how it is built.

### 11.1 Switching on uses the H1b holds, and S2 decides the proof (Q1 revised)

`ConfirmationBook` taps are gone: held changes are bound to the owner and the exact change and are
decided through the confirmation desk (`src/pa/channel/held_changes.py`), whose kinds already
include `workflow_on` (a `code` kind) and `skill_undo` (a `tap` kind). Revised recommendation for
Q1:

- **A `reads` workflow** switches on by itself after the check; its Undo is a held item of the
  `skill_undo` kind (a narrowing tap, AD-38 R5.3), offered in the interface that asked.
- **A `changes` workflow** switches on only through a `workflow_on` item: the existing Telegram
  flow, and in the app and the terminal the typed one-use app confirmation code (AD-38 S2). The
  desk accepts only a proof made from a spent code (`ProofVia.CODE`, `17a873e`), never a tap.

### 11.2 A `change` step takes today's path, holds included

Since this record, a direct owner write can be held: a task edit becomes a held edit (D4.20,
TV2-a), a calendar write after third-party text needs its one-use confirmation (AD-30), and app
turns hold changes (H1b-A). A `change` step takes exactly the path the same direct call would take
in that turn and interface. When that path holds the change, the run stops there and returns the
held item for the owner to decide; it never skips the step or runs the rest of the workflow past
it.

### 11.3 The chat tool budget is full

Measured on 30 Nov 2026: the chat agent's core tools use 2,000 of the 2,000 schema tokens that
`tests/unit/test_chat_budgets.py` allows. There is no room for an always-listed `workflow` tool.
Workflows use progressive disclosure instead, as shipped skills do: the context-pack section lists
at most 3 workflows (name, "use when", typed inputs), and the `workflow` tool is offered only in a
turn whose pack lists one, through the same `prepare` gate that unhides the skill tools. That turn's
extra schema is counted against the 6,144-token input cap before the model call. D7.6c measures the
cost of both.

### 11.4 Erasure goes through the one reach

Traces, workflows, their history and their `derived_from` edges join the single erasure reach
(`src/pa/db/erasure_reach.py`, H5a), so the forget preview counts them and the read-back verifies
them; `/forget chat`, `/memory forget` and `john sources exclude --forget` cover them like any other
derived store. The migration is 042 or later and follows the erasure views of migration 041.

### 11.5 Three interfaces

Only authenticated owner turns are traced, from any of the three interfaces; a `lan` (home Wi-Fi,
read-only) turn is never traced (AD-38 N1). The learned notice and its Undo go to the interface that
asked (H1a). `/workflows` and `john workflows` join the three-interface command parity of H1c.

### 11.6 Evaluation stays out, and H6 can measure it

This record keeps the `workflow` tool out of every evaluation mode, and the B2 and B3 conditions'
"learned procedure" is the D7 procedure, not an action workflow: AD-35 does not make B2 or B3
runnable. Its own development families (section 7) can be scored with H6's `john eval score` from
a separate manifest, in its own process.

### 11.7 The hosted model

The namer, the labeller and the chooser are roles like any other: on the Claude API (AD-34) they
pass its final-wire guard with the same input cap and episode budget, with no fallback between
providers; evaluation runs refuse the hosted provider.

### 11.8 Timing (Q3 resolved as a recommendation)

Phase 1 needs new core records, a migration, role cards and deliberate policy-test changes, all
integration-owner work, while H6-c, H1c, H2a, H2b, H3 and the APP-7 redesign are still open six days
before the 6 December delivery. Recommendation: build after the delivery (option C), keeping this
record as the design the report describes. Rodrigo may still choose phase 1 earlier.

**Decided by Rodrigo, 30 Nov 2026:** "Everything needs to be built before the 6th of december."
Both phases (D7.6a to D7.6e) are built before the delivery, in the order of section 10, with the
usual slice cycle (brief, implementation by subagents, review, integration gate).

### 11.9 Applied on adoption (30 Nov 2026)

The AGENTS.md wording of section 10 is applied. The BigBrain vault wording of section 10 (the AD-25
note, FR-23 to FR-25, the development-plan section) waits for Rodrigo, because the vault is
read-only for coding agents; `plan-sync` follows it.

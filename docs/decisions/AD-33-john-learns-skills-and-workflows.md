# AD-33: John learns text-only skills by himself, with an Undo; workflows that act still need one tap

- **Status:** adopted by Rodrigo 8 Nov 2026.
- **Supersedes:** the D4.17i chat ask-before-writing (AD-30 §14). The Yes and No buttons on a skill
  proposed in a chat turn are gone; the one-use-code mechanism they used now carries an Undo.
- **Amends:** AD-30 §5.1 and architecture H-3 as amended by AD-30 (AD-30 let the chat agent write
  text-only chat skills within size caps and with history). The chat agent no longer writes them.
- **Implements:** D4.17j.

## Owner decisions (Rodrigo, 8 Nov 2026)

- **Skills, "Learn, then tell me".** A background step looks across the owner's recent chats for
  something asked for repeatedly, at least 3 distinct owner turns, and writes a text-only chat skill
  on its own. The owner gets a short notice with an Undo button, and the skill shows under "Written
  by John AI" in `/skills`, where it can be turned off or deleted. In a single chat turn John no
  longer writes skills, so "remember X" cannot create junk.
- **Workflows, "Draft and test alone, one tap to switch on".** John may draft and test a workflow
  by himself and the owner switches it on with one tap. Part 2 is built: "Built: the switch-on
  tap" and "Built: drafting and the development validator" below. Nothing activates a learned
  workflow except the owner's tap (this overrides the backlog's D7.4 "may auto-activate eligible
  non-effect versions under standing policy").

## Evidence

On the real 4B model at D4.17h (8 Nov), "remember I prefer aisle seats" called
`skill {"action":"write","name":"seat-preference", ...}` in 3 of 3 runs and got `ok: skill saved`,
while the background owner-facts pass also stored the note. With the `memory` tool hidden the model
routes around it. At D4.17i the tap made the write an explicit owner decision, but the model still
proposed a skill on the plain "remember" in 3 of 3 runs and said it had saved it. No template
wording stopped it (lessons, 8 Nov: the small-talk wording is fragile). One chat turn is the wrong
place to decide that a skill should exist: a single "remember" is a fact, not a routine.

## Decision

1. **The chat `skill` tool only views.** Its schema offers `view` and a name. A `write` (or any
   other action, with the old `body` and `about` fields) is a quiet refusal: an `invalid_input`
   tool result, no effect line, no record, nothing stored, and the turn is still answered. The
   refusal counts as a tool call in the plan, so a laptop run can tell that the model made one.
2. **A background learner writes the skills** (`pa.agents.skill_learner`, `skill-learner.agent.md`,
   tool-free, typed, thinking off, one call per look, `AD-32` template). It runs in the supervisor's
   idle loop under the model lock, at most once every 6 hours and only when at least 3 new owner
   messages arrived since the last look. Input: only the owner's own answered messages of the last
   14 days (quoted, clipped, newest first until the 6,144-token budget is spent, counted whole
   before the call) and the names and descriptions of the existing chat skills. Output: at most one
   draft `{name, about, body, turns}`, where `turns` are the `t1`... references the model was shown.
3. **Code checks structure only.** The draft cites at least 3 distinct owner messages that were in
   the input (an unknown reference drops the draft); name, description and body parse as a chat
   skill (`parse_chat_skill_md`: no capability or tool key, plain text, about 800 tokens) and the
   whole text fits the 1,900-character preview cap and the body is at most 1,200 characters (what
   the card's 768 output tokens can emit); the name, as the registry will store it (spaces trimmed),
   is not a shipped, procedure, turned-off, existing or recently removed skill; at most one learned skill a day and 24 chat skills in all. A message whose
   turn read third-party text (`tainted` in the reply's plan) is never in the input.
4. **Write and tell.** A draft that passes is written with `SkillRegistry.write_chat_skill`
   (`turn_id` prefixed `learn_`, `derived_from` the cited messages). The learner only creates: a write that replaced a skill is put back and dropped. The registry allows 5 sources, so a draft that cites more records only the first 5; erasing a sixth cited message does not remove the skill. In Telegram the owner
   gets one code-written notice, "📝 I learned a skill: <name> — <about>" followed by the whole body (at most 1,900 characters with the name and description), with an Undo button, so the owner reads the text that is now live. In
   the terminal there is no notice; the skill is in `john skills` and `/skills`.
5. **Undo** is a one-use owner tap on the `ConfirmationBook` the D4.17i buttons used (a code bound
   to owner, channel and chat, ten minutes). It calls `remove_chat_skill` and keeps the history row.
   An expired or replayed tap, another owner, chat or channel, or a skill whose text changed since
   it was learned does nothing. An Undo or a delete is remembered: the name is listed to the model as "removed by the owner; do not learn again" and refused for 30 days. The book is in memory, so a restart expires pending Undo buttons;
   the skill is still in `/skills`.
6. **Erasure.** The skill's `derived_from` rows are the existing `chat_skill_derivations`
   (migration 029), so erasing or retracting a cited owner message, or `/forget chat`, deletes the
   skill and blanks its history text. No migration was needed.

## Boundaries (what did not change)

- A text-only skill is guidance the model may read, never a tool, a capability or a permission, so
  learning one in the background with an Undo stays inside H-3 as AD-30 amended it.
- **A workflow that acts is different.** It can reach a provider, so it still needs one owner tap
  before it runs (H-3, AD-25). When the later workflow slice drafts and tests one alone, the tap
  is the switch-on; the learner here neither drafts, stores nor activates a workflow, and no model
  output creates a job or schedule.
- **Note (18 Nov 2026, updated 30 Nov):** [AD-35](AD-35-learned-workflows-for-every-action.md)
  (design adopted 30 Nov 2026) is that later workflow slice, widened to every owner action. Code
  drafts an action workflow from the first clean, confirmed occurrence of a new action. A `reads`
  workflow switches on with an Undo; a `changes` workflow switches on through a held
  `workflow_on` item, with the typed app code in the app and the terminal (AD-35 section 11.1).
  Text skills keep the rule of 3 or more turns above.
- Model output stays untrusted data: the learner's text is validated by code and written as data;
  nothing in it is executed.
- Third-party text never reaches the learner: only conversation turns the owner wrote, and not the
  ones whose turn read a source.

## Consequences and residual risk

- Text the owner pasted into three turns could be paraphrased into a skill; this is bounded by text-only skills, no tools, the fence around skill text, Undo and `/skills`.
- A skill can be learned from a coincidence of three similar requests. It is bounded by one a day,
  24 in all, 800 tokens, the owner's Undo and `/skills` (turn off, delete), and a history row.
- A learned skill that the model later views taints no turn (it was written from clean turns), but
  the owner's own wording is in it: a skill is a paraphrase by the 4B model of what was asked.
- The Undo is open for ten minutes. After that the owner uses `/skills`.
- Not verified on the real model: whether the 4B model drafts sensible skills, and how often it
  drafts none when it should. The laptop measures it; offline tests prove the rules around it.

## Built: the switch-on tap (D7, 8 Nov 2026)

- **When.** A supervisor step (every 5 minutes, no model call) reads the registry. For each skill
  it takes the newest validated version whose own stored report passed, when the skill has no
  active version, the version is not an imported blueprint and learning is in `development` mode.
  A candidate, a rejected or a suspended version is never offered.
- **The notice.** One code-written message, `⚙️ I learned a workflow: <name> v<N> (reads|changes) —
  <goal>`, then the stored steps (cut at 1,800 characters), with a Switch on and a Not now button.
  Both carry the same one-use code (`ConfirmationBook`, ten minutes) bound to owner, channel, chat
  and the exact `(name, version, content_hash)`; the notice intent names the version, so a version
  is offered once, tapped or not, also after a restart.
- **Switch on** reaches `SkillRegistry.activate` only through `SkillListing.switch_on_offered`,
  which refuses (writing nothing) unless the stored version still has the shown hash, is
  validated, is the newest that passed, and the skill has no active version; the consent is made
  there from the tap handler's own context. The worker, the agents and the sweep never import the
  module that holds the tap (`tests/policy/test_skill_boundaries.py`).
- **Not now** writes nothing. A replayed, expired, foreign (owner, channel or chat) or altered tap
  does nothing; a version validated after the notice makes the tap refuse.
- **Not built here.** Pending codes are in memory: after a restart the owner uses
  `/skills enable <name>`.

## Built: drafting and the development validator (D7.3, 8 Nov 2026)

- **Idle pass** (`pa.skills.background`, supervisor step `skill_work`, every 5 minutes, personal
  chat runtime only, owner's question first). It records the owner's authenticated corrections as
  lessons (`LearningService.reconcile_feedback`; the only lesson source wired live, a verified
  outcome is not recorded anywhere yet), runs at most one `process_next_review` under the model
  lock inside its persisted two-call budget, then validates at most one learned candidate.
- **Limits.** One review per 30 minutes and 8 a day, read from `skill_reviews` so a restart does not
  reset them; one validation per 5 minutes; a candidate is validated once, a failure is stored as a
  failed report (REJECTED) and never retried. Only the `development` policy runs; `frozen` and
  `paused` run nothing (the queued review is cancelled without a model call).
- **Validator** (`pa.skills.validation`, development only, no model). Checks: plain body and no
  capability, owner isolation (the manifest's facts, trace events and feedback exist for this owner),
  no date, time, amount, identifier or 20-character quotation copied from a source, and one
  code-owned schedule case that needs a legal slot inside the owner's own preferred window. A passed
  report makes the version VALIDATED, which is what the Switch-on notice looks for. The reports are
  `development_only` and are not D8 promotion evidence.
- **Never activates.** Neither module nor the supervisor step calls `activate` or makes a consent
  (`tests/policy/test_skill_boundaries.py`).
- **Known limits.** The notice step offers a version only while its skill has no active version, so
  an improved version of an active skill is validated but not offered until the owner turns the
  older one off. A review needs a validated parent in the family; without one it fails with no model
  call. Not verified on the real model.
- **Security review follow-ups (8 Nov).** A version whose source events were retracted or erased
  is not validated, not offered and refused on the tap (`SkillRegistry.support_intact`). A notice
  whose steps do not fit in 1,800 characters carries no Switch on button and points to
  `/skills <name>`; drafted lines are code spans. The leak check compares NFKC, casefolded,
  alphanumeric-only runs of 21 characters against every supporting source body and the owner's
  timing and style fact values. Isolation is structural (every query is keyed by the owner) plus a
  deny list: the IDs of the other owners in the database, never their rows. The review prompt
  fences the parent text and the fact values.
- **Learning is on by default.** In personal mode the first idle step with no policy row sets
  `development` learning (no auto-activation) and logs it. The owner turns it off or on with
  `/skills learning on|off` (also `john skills learning on|off`), owner channel only; a frozen
  catalog is not thawed from there.

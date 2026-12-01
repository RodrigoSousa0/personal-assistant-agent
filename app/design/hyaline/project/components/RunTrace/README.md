# RunTrace

The record of one episode, from the moment something was noticed to the check that it worked. It answers "why did you do that?" and, when something went wrong, "where did it stop?".

## Anatomy

- Head: what was done as a title, the episode and date, and a Badge with the outcome.
- `ol.hy-trace`: six stages in a row, Notice, Retrieve, Prepare, Policy, Act, Verify. Each `li` holds a `button.hy-trace__stage` with a dot, the name and a mono time. The `li` takes `is-done`, `is-now` or `is-failed`; the line leading into a reached stage is ink.
- A panel under the rail shows the selected stage as a KeyValue of three or four rows.

## What each stage shows

| Stage | Rows |
| --- | --- |
| Notice | Source, the words read, what it became |
| Retrieve | Facts used, evidence and its share of the context budget, the skill chosen |
| Prepare | The proposal, what was checked, the model and how long it took |
| Policy | The rule that applied, how the owner was asked, the decision |
| Act | What was written, the receipt, the approval it used |
| Verify | What was read back, and whether it matches |

## Behaviour

- The rail is a tablist: arrow keys move between stages, and the panel is a live region.
- While an episode runs, the current stage is `is-now` (info outline) and later ones are plain. A failed stage is `is-failed` (danger); stages after it stay plain and the Badge says "Stopped at Act".
- Replay steps through the stages 500ms apart. It is for demos and reviews, not shown by default in the product.

## Rules

- Plain words first, identifiers second. "Calendar writes need your approval", then the receipt id.
- Quote the evidence; never show raw prompts or secrets.
- Versions (model, prompt, skill) live in the panel, not on the rail.
- Opened from "Why this?" on an ObligationCard, or from an ActionReceipt.

## Don't

- Don't collapse stages that were skipped; show them plain so the shape stays the same.
- Don't use it as a loading indicator.

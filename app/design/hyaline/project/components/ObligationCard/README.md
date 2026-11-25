# ObligationCard

One thing the assistant noticed without being asked: a changed class, a bill, a deadline. It shows where it came from, how far along it is, and the next step.

## Anatomy

1. Head: an icon and the kind ("Schedule change", "Bill", "Deadline"), with a Badge for the phase.
2. Title: the obligation as a fact, with its date.
3. `div.hy-phase`: five segments, Noticed, Remembered, Prepared, Acted, Verified. Past ones are `is-on`, the current one `is-now`. `ol.hy-phase__names` labels them; the rail carries the step as an `aria-label`.
4. `blockquote.hy-evidence`: the exact words it read, then the source and the time it was read.
5. Next step: one sentence in plain words.
6. Actions: one primary ("Review the change"), one to dismiss ("Not relevant"), and "Why this?" which opens the RunTrace.

In a list, the compact row is icon, title with one line of status, and the phase Badge.

## Phases and tone

| Phase | Badge | Meaning |
| --- | --- | --- |
| Noticed | neutral | Seen in a source, nothing decided |
| Prepared | info | A next step is ready |
| Needs you | warning | Waiting for an approval or for something only you can do |
| Acted | info | Done, not checked yet |
| Verified | positive | Checked again in the source after acting |

## Rules

- Evidence is quoted, never paraphrased, and always dated. If there is no evidence, there is no card.
- The next step names what will change and where. "Move the gym session to 18:00", not "Optimise your week".
- One primary action. Payments, messages to other people and anything outside the standing permissions say whose move it is.
- "Not relevant" is always available and never asks why.

## Don't

- Don't show confidence as a percentage; show the evidence.
- Don't stack more than four full cards. Past that, use rows, and the DailyDigest.

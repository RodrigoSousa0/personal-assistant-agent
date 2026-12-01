# AssistantHome

The home screen of a proactive personal assistant, built only from Hyaline components. It is organised by who has to act, not by app.

## Layout

A 1280px page in three columns under a full-width header.

| Region | Components |
| --- | --- |
| Header | The assistant's mark, a one-sentence summary as the title, a source status line, "Memory" and the primary "Talk to it" |
| Left, widest | DailyDigest without its own head: Needs you, Handled, Watching |
| Middle | The one open ExactApproval, with its evidence, under a warning BorderBeam; then the last episode as a compact RunTrace |
| Right | SourceHealth as compact rows; "Learned this week" with MemoryFact and SkillCard rows |

## Rules

- The header sentence is the whole state: "Two things need you." If nothing does, it says so and the middle column shows the last receipt instead of an approval.
- Only one approval is open at a time. Others wait in "Needs you".
- The BorderBeam runs only while an approval is waiting; it is the single moving thing on the page after the digest rows have arrived.
- Every row leads to its full component: an obligation to ObligationCard, a handled item to ActionReceipt, a fact to MemoryFact.
- A stale source is visible from the header without scrolling.
- Below 1024px the columns stack in the order middle, left, right: the approval first.

## Don't

- Don't add charts. Nothing here is a metric.
- Don't split by source (a Calendar tab, a Mail tab). The owner thinks in obligations.

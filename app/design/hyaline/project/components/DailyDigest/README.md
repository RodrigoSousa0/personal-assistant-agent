# DailyDigest

The brief the assistant gives once a day: what needs the owner, what it already handled, and what it is only watching. The point is less to remember, so the list is short and sorted by who has to act.

## Anatomy

- Head: the date as the title, then one sentence with the two counts.
- Three groups, in this order, each a `div.hy-digest__group` with a small label and a List:
  - **Needs you**: warning icon, the fact, one line of context, and one button that does the thing ("Review", "Mark as paid").
  - **Handled**: positive check, what was done, why it was allowed, and a ghost "Undo".
  - **Watching**: an eye, what is unresolved, and no action.
- Foot: "Nothing else needs you today", plus any source that is not current.

## Motion

The rows arrive once, 45ms apart, rising 8px over 300ms. This is the page's one orchestrated moment; nothing else on the screen animates in. Under reduced motion they are simply there.

```js
import { animate, stagger } from "animejs"

animate(".hy-digest__group .hy-list__row", { opacity: [0, 1], y: [8, 0], duration: 300, ease: "out(3)", delay: stagger(45) })
```

## Rules

- "Needs you" holds five items at most. If there are more, the assistant has not done its job; show the five nearest and a count.
- Each row is one obligation and one action. Details open the ObligationCard.
- "Handled" always says under which permission or approval it was done.
- An empty "Needs you" is the best state: say "Nothing needs you today" in the head, and keep the other groups.
- The foot states blind spots plainly. A brief that hides a stale source is worse than no brief.

## Don't

- Don't add streaks, scores or praise.
- Don't repeat yesterday's handled items.

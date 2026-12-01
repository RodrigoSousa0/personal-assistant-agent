# ProactiveNotice

The message the assistant sends when it has noticed something and the owner is not in the app: a notification that can be understood, and usually answered, from the lock screen.

## Anatomy

- Head: the assistant's mark at 20px, its name, the time.
- Title: the fact, with its date. 15px, medium.
- Body: the consequence and the proposal, two sentences at most.
- Up to two actions, equal width, 40px: the primary answers ("Approve"), the other opens the app at the ApprovalSheet ("See the change").
- Older notices sit under it, dimmer, without actions.

## When to send one

| Situation | Notice? |
| --- | --- |
| Something needs the owner before a deadline today | Yes, at once |
| A routine change was handled under a standing permission | No. It goes in the digest |
| The morning brief | One, at the time the owner chose |
| An action failed, or the read-back differs | Yes, at once, saying what was found |
| A source went stale | Only if a decision is waiting on it |
| Reminder for an unanswered proposal | Once, then it expires into the digest |

## Rules

- The title must stand alone: lock screens truncate the body.
- "Approve" on the notice is allowed only when the notice itself shows the whole change in words (here: one event, one new time, one reminder). Anything with more fields offers "See the change" as the primary instead.
- Nothing private in the text beyond what the owner would accept on a lock screen: no amounts, no names of other people, unless they turned that on.
- Quiet hours are the owner's, set in SourceSettings. Nothing is urgent enough to break them except what they listed.
- Never more than three notices a day apart from the brief. If there would be more, they are grouped into one.

## Don't

- Don't send "Just checking in" or anything without a fact in it.
- Don't use the notice for praise, streaks or summaries of the assistant's own activity.

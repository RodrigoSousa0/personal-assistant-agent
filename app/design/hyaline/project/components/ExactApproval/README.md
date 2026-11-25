# ExactApproval

The assistant asks before it changes something, and the approval covers exactly what is shown: this event, these fields, these values, until this time. If any of it changes, the approval is void and it asks again.

It is the stricter relative of ApprovalCard. Use ApprovalCard when an agent wants to run a command; use this when it will write to someone's calendar, tasks, notes or mail.

## Anatomy

1. Head: warning icon, the question as a sentence, one line of reason, and `span.hy-expiry` with the time left.
2. `div.hy-change`: a three-column table, field, now, after. Changed values are struck on the left (`hy-change__old`) and medium weight on the right (`hy-change__new`). Unchanged fields are listed too, in plain text.
3. Two facts as a KeyValue: what it touches, and whether it can be undone.
4. Actions: "Approve this change" (primary), "Edit", "Decline".
5. After the decision the actions are replaced by one status line, and the card's edge turns positive or danger.

## Behaviour

- `hy-expiry` reads `--hy-p` from 1 to 0 for its ring and shows minutes and seconds. Under two minutes it takes `is-low` and turns warning. At zero the card says it expired and that nothing was changed.
- If the proposal changes while the card is open, the changed value takes `is-changed`, a warning Banner says what changed and why, and the timer starts again. The person approves the new values or declines.
- An approval is used once. The receipt (ActionReceipt) names it.

## Rules

- Show every field that will be written, including the ones staying the same. The person is approving the whole write.
- Money, messages to other people and deletions always need this card. Routine changes inside standing permissions don't; they show up in the DailyDigest as handled.
- The primary label says what happens: "Approve this change", never "OK" or "Confirm".
- Never pre-tick, never auto-approve on a timer. Expiry means no.

## Don't

- Don't summarise the change in prose in place of the table.
- Don't bundle two writes into one approval.

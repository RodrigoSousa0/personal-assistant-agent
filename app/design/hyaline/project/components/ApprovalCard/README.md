# ApprovalCard

An agent has stopped and is asking a person before it does something that matters.

## Parts

- `article.hy-glass.hy-glass--card.hy-approve`, inline in the thread or the run view where the agent stopped. Not a Dialog: the person may need to scroll back and read before deciding.
- **Ask**: a neutral icon disc in `warning`, a question as the title ("Approve this command?"), and one sentence on what the agent wants and where it paused.
- **Exactly what**: `hy-approve__what`, the literal command, request or diff in mono type. Never a summary in its place.
- **Consequences**: a small KeyValue: can it be undone, what it touches.
- **Scope**: an optional Checkbox to allow the same kind of action for the rest of the task. Unchecked by default.
- **Actions**: "Approve and run" as the primary Button, "Deny" beside it, and a ghost "Ask the agent why".

## After the decision

The card stays in place and collapses to one row: `is-approved` or `is-denied`, who decided and when, and what the agent did next. The border takes the outcome's tone and the text states it.

## Rules

- Nothing runs until a person presses the button. No countdown, no default on Enter from elsewhere on the page.
- The primary button names the effect. "Approve and run", not "OK".
- One card per decision. If the agent needs three approvals, it asks three times or groups them into one plan to approve.
- Raise a StatusIsland or a notification when a card is waiting and the person is elsewhere.

## Don't

- Don't pre-tick the wider permission, and don't word it so that denying sounds like an error.
- Don't hide the command behind "Show details".

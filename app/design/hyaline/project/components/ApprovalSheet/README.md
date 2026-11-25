# ApprovalSheet

ExactApproval on a phone: a bottom sheet that rises over whatever the owner was looking at, shows the one change, and takes a thumb to answer.

## Anatomy

- A BottomSheet at `glass-3`, two detents: 330px shows the question and the buttons, 590px shows everything.
- Head: the question, one line of reason, and the Expiry ring with the time left.
- The Change table at 15px, including fields that stay the same.
- The Evidence quote, then one line on what it touches and whether it can be undone.
- Actions pinned to the bottom: "Approve this change" full width and 52px tall, then "Edit" and "Decline" side by side at 48px.
- After the decision the buttons are replaced by one status line and the sheet closes by itself two seconds later.

## Rules

- Everything that ExactApproval says applies: the approval covers exactly what is shown, once, until the timer ends. A changed proposal replaces the table, says what changed, and restarts the timer.
- Opened by tapping a "Needs you" row or a ProactiveNotice. It never opens by itself over another task.
- Dragging the sheet down does not decline. It leaves the proposal waiting in "Needs you".
- Approve is the only primary button and sits lowest, under the thumb. Decline is never styled as danger: saying no is normal.
- For anything that cannot be undone, replace the primary button with SlideToConfirm.

## Don't

- Don't hide the table behind "Show details". The table is the approval.
- Don't use a system alert for this; an alert cannot show the change.

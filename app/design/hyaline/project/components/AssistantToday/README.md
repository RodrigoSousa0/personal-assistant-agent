# AssistantToday

The assistant's home screen on a phone. The title is the state of the day, and the list under it is the DailyDigest as cells.

## Anatomy

- Status bar, then a large app bar. Its top row holds the source status ("3 of 4 sources current", with a dot that turns warning when one is stale) and a notifications button. Its title is the summary: "Two things need you", or "Nothing needs you today".
- Three cell groups: Needs you (68px rows, warning icon), Handled (positive check), Watching (eye). Every row is a link with a chevron to its ObligationCard or ActionReceipt.
- A closing line: "Nothing else needs you today."
- Tab bar: Today, Memory, a centre microphone for QuickCapture, Chat, Sources.

## Rules

- The title is a sentence that changes, not the word "Today". It is the first thing read on unlocking.
- "Needs you" rows are two lines: the fact, then whose move it is. No buttons in rows; the row opens an ApprovalSheet.
- At most five rows in "Needs you". The rest are counted in the group title.
- The centre action is always capture. Telling the assistant something must never be more than one tap away.
- Rows arrive once, 45ms apart. Pull to refresh re-reads the sources; it does not replay the entrance.
- Touch targets are 56px or more, 68px for the two-line rows that matter.

## Don't

- Don't show a badge count on the tab bar for handled items. Only "Needs you" counts.
- Don't put a chat composer on this screen. Chat has its own tab.

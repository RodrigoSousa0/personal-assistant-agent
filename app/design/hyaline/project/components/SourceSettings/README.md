# SourceSettings

One phone screen that holds the whole contract between the owner and the assistant, in three questions: what may it read, what may it do, when may it speak.

## Anatomy

A CellList in three groups and one last row.

- **It reads**: one row per source with a Switch. The second line gives state and coverage ("Current. Next 60 days."). A stale source shows its line and icon in warning.
- **It may**: one row per kind of action, with its level as the value: Always, Ask each time, or Never. The row opens a picker with those three and one sentence on what each means.
- **It speaks**: the brief time, quiet hours, and a switch for showing details on the lock screen.
- **Pause everything**: one danger row. It stops reading, acting and notifying until turned back on, and says so in the Today title.

## Rules

- Three levels only. "Always" means it acts and reports it under Handled; "Ask each time" means an ApprovalSheet; "Never" means it will say so if asked.
- New kinds of action start at "Ask each time". Messaging other people and spending start at "Never".
- Every change here takes effect at once and is itself listed in Handled ("You set calendar changes to Always").
- Coverage is always stated in the row; no source is "all of it".
- Pausing a source does not forget what was learned from it. Forgetting is in MemoryList, and the row's detail screen offers both.

## Don't

- Don't bury permissions under an "Advanced" screen.
- Don't use a slider or a percentage for autonomy. The three words are the scale.

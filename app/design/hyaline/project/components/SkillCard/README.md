# SkillCard

A procedure the assistant wrote for one person from what they did and what they corrected. It shows what the procedure does, how it was checked, and lets the owner turn it on or off.

## Anatomy

1. Head: icon, a mono version, and a Badge: Draft, Validated, Needs you, Active, Off.
2. Name as a task ("Reschedule around a moved class") and one sentence describing the behaviour in the owner's terms.
3. Steps: Drafted, Validated, Active.
4. KeyValue: learned from (which corrections or habits), checked on (cases passed), used (count and last date), may (what it is allowed to read and write).
5. Actions. Active: "See what changed in v3" and "Turn off". Waiting: "Turn on" (primary) and "Not for me".

## Rules

- The description is behaviour, not implementation. No prompt text.
- "Learned from" is specific: "4 of your corrections", "after you snoozed three bill reminders". A skill with no personal origin isn't shown as personal.
- A skill that can change something outside the assistant never activates by itself. It waits as "Needs you", and says why.
- Each new version is a new card state with a diff behind "See what changed". The old version stays available to turn back to.
- "Turn off" is immediate and reversible.

## Don't

- Don't show a marketplace of skills. This is one person's library.
- Don't rate skills with stars or scores; show the checks and the use count.

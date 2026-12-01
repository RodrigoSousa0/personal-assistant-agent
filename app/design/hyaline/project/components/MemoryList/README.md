# MemoryList

Everything the assistant remembers about its owner, as a list on a phone. Search it, filter it by kind, and swipe any row to correct or forget it.

## Anatomy

- Large app bar: a count ("42 facts, 3 skills"), an add button, the title.
- A search field, 44px, then filter chips in one scrolling row: All, Routines, People, Preferences.
- One SwipeRow per fact: an icon for the kind, the fact as a sentence, then a line with its kind, source and date.
- Swiping left reveals two actions: Correct (neutral) and Forget (danger text on a faint danger tint).
- A snackbar confirms "Forgotten: …" with Undo for six seconds.

## Rules

- A row is the current version of a fact. Tapping it opens MemoryFact with the history.
- Facts are sentences in the owner's words, never keys and values.
- Forget is one swipe and one tap with an Undo, not a dialog: forgetting should be easy. After the Undo window, the fact and everything derived from it are gone, and the snackbar's last message says so.
- Correct opens the sentence for editing in place.
- Newest first. Search matches the sentence and the source.
- Things about other people are marked "Person" and are the first to be offered for review.
- Both swipe actions are also in a menu on long press, and on the MemoryFact screen: swiping is a shortcut, never the only way.

## Don't

- Don't group by source app.
- Don't show how often a fact was used here; that is on MemoryFact.

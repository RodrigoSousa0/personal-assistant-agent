# SwipeRow

A list row that slides aside to show one or two quick actions. With it, the Snackbar that lets the person take the action back.

## Use

- `div.hy-swipe` holding `div.hy-swipe__actions` (the buttons, right-aligned) and `div.hy-swipe__row` on top of them. `Hyaline.swipe(root)` handles the drag.
- The row is solid `surface-raised`, not glass: something is hidden behind it, and glass would show it through.
- Each action is 76px wide with an icon over a 12px label. The last one, nearest the edge, is the main one: `positive` text on a faint positive tint. A second, `is-later` or `is-quiet`, is neutral; `is-danger` is for removing. They are tinted, never filled. Two at most.
- Dragging past a third of the actions' width opens the row; less, and it closes. Both settle with the `settle` spring.

## Snackbar

- `div.hy-glass.hy-glass--3.hy-snack` with `role="status"`: one sentence and one button, pinned above the tab bar.
- It confirms the action in the row's own words ("Cook dinner done") and offers Undo for 6 seconds. One snackbar at a time; a new one replaces the old.

## Rules

- Swipe actions are shortcuts. The same actions must be reachable by tapping the row, for people who never find the swipe and for screen readers.
- Only reversible actions go behind a swipe. Delete uses the row's detail screen and a confirmation.
- Show the gesture once: on first use, the first row opens a little and closes.
- Vertical scrolling always wins over a diagonal drag (`touch-action: pan-y`).

## Don't

- Don't put actions on both sides, or more than two on one side.
- Don't complete an action on a full swipe without the Undo snackbar.

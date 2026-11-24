# BottomSheet

A panel that rises from the bottom edge for a short task: a form, a picker, details on a row. The phone's replacement for Dialog, Sheet and Menu.

## Use

- `section.hy-glass.hy-glass--3.hy-bsheet` with `role="dialog"` and `aria-modal`, over a `hy-phone__scrim`. Top corners `radius-xl`, flush to the sides and bottom.
- First child is `button.hy-bsheet__handle`: a 36px grip in a 32px tall hit area. Then a head (title, close button), the content, and the primary Button full width at the bottom, inside the thumb's reach.
- `Hyaline.bottomSheet(sheet, [250, 470])` takes the visible heights it may rest at. Dragging the handle follows the finger; on release it settles on the nearest height with the `settle` spring. No overshoot.

## Behaviour

- Opens at the height that fits its content, up to 90% of the screen. Past that the content scrolls inside and the sheet stays put.
- Closes on the close button, a tap on the scrim, the system back gesture, or a drag below the lowest height. Unsaved input asks first.
- The keyboard pushes the sheet up; the focused field stays visible above it.
- Focus moves into the sheet and returns to the trigger on close. Arrow keys on the handle step between heights.
- A menu on a phone is a sheet of CellList rows, not a floating popover.

## Rules

- One sheet at a time. A second step replaces the content of the first; it does not stack.
- `glass-3` blurs. Nothing inside it blurs again: fields and chips are `glass-control`.
- Reduced motion: the sheet fades in at its resting height.

## Don't

- Don't use a sheet for a whole flow of more than two steps. Push a screen.
- Don't put the only way to dismiss at the top of a tall sheet.

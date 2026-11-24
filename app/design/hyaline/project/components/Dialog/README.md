# Dialog

A decision that must be made before anything else continues. Use rarely.

## Use

- `hy-scrim` covers the page in `scrim`; the dialog is `hy-glass hy-glass--3 hy-dialog`, at most 480px wide, `radius-xl`.
- Structure: a `heading` that asks the question, one short paragraph of consequences, an optional field, then `hy-dialog__actions` right-aligned with the safe choice first.
- `role="dialog"` (or `alertdialog` for destructive confirmation), `aria-modal="true"`, labelled by its heading. Trap focus inside, close on Escape, return focus to the trigger.
- Destructive confirmation names the thing in the title and both buttons: "Delete yolo11n-pruned-40?", "Keep run", "Delete run". For data that cannot be recovered, ask the person to type the name.

## Choosing a surface

| Task | Surface |
| --- | --- |
| Rename, edit one value | Inline, in place |
| Edit a record with several fields | Side sheet (a `hy-glass--3` panel from the right, 420px) |
| Confirm something destructive or blocking | Dialog |
| A multi-step task | Its own page |

## Motion

Scrim fades in over `dur-base`. The dialog materialises over `dur-slow` and dissolves over `dur-fast`. No slide from the bottom on desktop; sheets slide 16px from their edge.

## Don't

- Don't blur the scrim. One blur per stack: the dialog already has it.
- Don't open a dialog from a dialog.
- Don't use "Yes" and "No" as button labels.

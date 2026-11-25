# HoldButton

A button that only fires after being held, for actions that are costly to trigger by accident but too frequent for a Dialog.

## Use

- `button.hy-btn.hy-hold` with the label in a `span data-label`. Add `hy-btn--danger` when the action destroys something.
- `Hyaline.hold(el, 1200, onDone)` runs it. `data-holding` and `data-done` set the text for those two states.
- A fill sweeps left to right while held. Letting go early drains it and restores the label. At full, the button turns `positive`, the label says what happened, and it stops responding until reset.
- Works with pointer, touch and keyboard: holding Space or Enter fills it the same way.

## When to use which

| Situation | Use |
| --- | --- |
| Reversible | A plain Button, then a Toast with Undo |
| Irreversible, done often by experts | HoldButton |
| Irreversible and rare, or needs explaining | Dialog with the object named |
| Starts something physical or expensive | SlideToConfirm |

## Rules

- The idle label says to hold: "Hold to delete". Never a bare "Delete" that silently ignores a click.
- 1200 ms is the default. Go no lower than 800 ms and no higher than 2000 ms.
- Say what happened in text when it completes; the fill is not the only signal.

## Don't

- Don't use it for the primary action of a view.
- Don't put two hold buttons for different outcomes side by side without labels that differ at a glance.

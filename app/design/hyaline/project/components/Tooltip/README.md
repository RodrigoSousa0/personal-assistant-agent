# Tooltip

A short label that appears next to a control on hover and on keyboard focus.

## Use

- Wrap the trigger in `span.hy-has-tip` and add a `span.hy-tip` with `role="tooltip"` after it. It shows above by default; `hy-tip--bottom` shows below. In a Dock it shows to the side.
- Text is two to five words, sentence case, no full stop. A shortcut may follow in a `hy-kbd`.
- Every icon-only button has one, and its text matches the button's `aria-label`.
- It appears after a short delay on hover, at once on focus, and disappears on Escape, blur or pointer leave. `dur-fast`, 4px of travel.
- The tooltip is solid `surface-overlay`, not glass: it is tiny, and it must be legible over anything.

## Don't

- Don't put essential information only in a tooltip. Touch screens never show it.
- Don't put links, buttons or more than one line in a tooltip. Use a popover.
- Don't add tooltips that repeat a visible label.

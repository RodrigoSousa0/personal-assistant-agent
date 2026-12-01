# Toast

A short message over the page that reports the result of something the person just did.

## Kinds

| Kind | Looks like | Behaviour |
| --- | --- | --- |
| Result | A `positive` check, a title, one line | `role="status"`. Leaves after 5 seconds; pauses on hover and focus. |
| Undo | A result with an "Undo" button | Stays 8 seconds. Undo reverses the action and shows nothing further. |
| Progress | A spinner, a title, a thin Meter and a count | One toast follows the task from start to finish: it changes in place to a result or a failure. Never spawn a second toast for the same task. |
| Failure | A `danger` triangle, what happened, what to do | `role="alert"`. Stays until dismissed. |

## Use

- `hy-glass hy-glass--3 hy-toast`: a 20px icon, `hy-toast__body` (title, optional line), at most one action.
- Stack in `hy-toasts`, bottom-right on desktop, bottom-centre on phones, newest at the bottom, three at most.
- The title repeats the verb of the button that caused it: "Delete run" gives "Run deleted".
- Prefer Undo to a confirmation Dialog for anything that can be reversed.

## Motion

Enter with materialise, leave with dissolve. A progress toast swaps its icon and text without re-entering.

## Don't

- Don't use a toast for something the person must act on. Use a Banner or a Dialog.
- Don't stack a toast per file in a batch. Show one with a count.

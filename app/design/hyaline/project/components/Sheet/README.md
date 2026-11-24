# Sheet

A panel that slides in from the right to edit one record while its list stays visible behind.

## Use

- `aside.hy-glass.hy-glass--3.hy-sheet`, 420px wide, inset `space-4` from the top, right and bottom edges, over the `scrim`.
- Three parts: `hy-sheet__head` (title, one `hy-meta` line naming the record, close button), `hy-sheet__body` (scrolls), `hy-sheet__foot` (Cancel, then the one primary action).
- `role="dialog"`, `aria-modal="true"`, labelled by its title. Focus moves in on open, is trapped, and returns to the trigger on close. Escape closes.
- If there are unsaved changes, closing asks once: "Discard changes?" with "Keep editing" and "Discard".
- Below 720px it becomes full width and rises from the bottom.

## Motion

Enters with opacity and 16px of travel from the right over `dur-slow`; leaves over `dur-fast`. On a touch drag, release with `spring.carry`.

## Don't

- Don't use a sheet for a single field. Edit it inline.
- Don't open a sheet from a sheet.
- Don't put the primary action in the header.

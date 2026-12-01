# Kanban

Work sorted into lanes by state, with cards that move between them.

## Parts

- `div.hy-board`: lanes side by side, at least 220px each; the board scrolls sideways when they do not fit.
- `section.hy-glass.hy-glass--card.hy-lane`: a `glass-1` column with a head (lane name, count) and its tickets.
- `article.hy-glass.hy-glass--2.hy-ticket`: a `glass-2` card inside the lane. Title in `label` type, one line of `meta`, and a foot with a Badge on the left and the owner's Avatar on the right.

## Behaviour

- Drag a ticket to another lane; the target lane shows a dashed `accent` outline. Drop appends it and both counts update.
- Every drag has a keyboard twin: focus a ticket and press Alt with Left or Right to move it one lane. A "Move to" Menu on the ticket does the same on touch.
- Moving a ticket is immediate and reversible, so it gets a Toast with Undo, not a confirmation.
- A lane with nothing in it keeps its head and shows one line: "Nothing queued."

## Rules

- Three to five lanes. More than that is a DataTable with a status column.
- A ticket shows at most five things. The rest lives in a Sheet that opens on click.
- Lanes are states, left to right in the order work flows. Do not use lanes for people or priorities.

## Don't

- Don't colour whole lanes or tickets by status. The Badge carries it.
- Don't lift the ticket with a large scale or a tilt while dragging; a 1px rise is enough.

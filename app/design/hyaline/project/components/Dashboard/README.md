# Dashboard

A reference page that puts the system together. Copy its structure, not its content.

## Structure

- `body.hy-backdrop.hy-backdrop--grain`. A two-column grid: a sticky 248px Sidebar and the main column, `space-4` gutters and inset.
- **Top row**: Search on the left; on the right a StatusIsland pill for work in progress, notifications, and the view's one primary Button.
- **Greeting**: `display-sm` type directly on the field with one sentence of status, and the range Segmented on the same baseline.
- **Numbers**: a hero StatCard spanning two rows, two standard cards, and a strip card underneath. Three shapes, one material.
- **Detail**: two `glass-1` panels side by side, a compact DataTable (wider) and an ActivityList.

## What makes it balanced

- About 60% backdrop and panel glass, 30% cards and rows, and the accent in four places: the primary button, the hero sparkline, the meter, the island's ring.
- One staggered materialise on load. Nothing moves after that except in response to a person.
- Below 900px the sidebar leaves the grid and everything stacks in reading order.

## Don't

- Don't give every card the same size. The hero earns its space; the others support it.
- Don't add a second accent-filled button to the top row, or put the table on the bare backdrop.

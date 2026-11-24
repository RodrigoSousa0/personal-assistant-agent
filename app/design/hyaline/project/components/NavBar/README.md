# NavBar

A floating pill of top-level destinations. It hovers over the backdrop with page content scrolling beneath it.

## Use

- `nav.hy-glass.hy-nav` with `hy-nav__item` links. Mark the current page with `aria-current="page"`; it takes the `glass-control-hover` fill and `ink` text.
- Three to six destinations, one word each, with an optional 16px icon.
- Fixed to the top with `space-4` margin, centred or left-aligned with the content grid. `z-nav`.
- Utilities (search, notifications, account) sit in a second pill on the right.

## Responsive

Below 720px the bar keeps icons and drops labels, or moves to the bottom as a row Dock. Never wrap to two lines.

## Motion

In React the active fill is one element with a shared `layoutId` that slides between items using `spring.settle`.

## Don't

- Don't mix navigation and actions in the same pill.
- Don't hide the current page indicator on hover of another item.

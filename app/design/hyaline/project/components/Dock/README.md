# Dock

An icon-only rail for a product's main sections. Vertical on the left edge on wide screens, a row at the bottom on phones.

## Use

- `nav.hy-glass.hy-dock` (add `hy-dock--row` for the bottom bar) with 40px `hy-dock__item` buttons.
- Every item needs `aria-label` and a `hy-tip` tooltip that shows on hover and on keyboard focus.
- The current section takes the `accent` fill with `on-accent` icon. This is the one place the accent marks location instead of action, so a Dock screen has no other accent-filled nav.
- Four to six items. Settings goes last.

## When to choose it

| Pattern | Use when |
| --- | --- |
| Dock | The product has few sections and the content needs the width |
| Sidebar | Sections have sub-pages, counts or labels people need to read |
| NavBar | Marketing pages and apps with three to six flat destinations |

## Don't

- Don't use icons people have to learn. If the icon needs its tooltip to be understood, use a Sidebar.
- Don't put a Dock and a Sidebar on the same screen.

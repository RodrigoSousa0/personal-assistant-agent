# Sidebar

A glass panel of labelled navigation for products with more than six destinations, sub-pages, or counts worth showing.

## Parts

- `aside.hy-glass.hy-sidebar`, 248px wide, `radius-xl`, inset `space-4` from the viewport edge so the backdrop frames it.
- **Brand**: the product mark and name. **Search**: a button that opens the CommandPalette, with its shortcut.
- **Groups**: `nav.hy-sidebar__group`, optionally under a `hy-sidebar__heading` in `meta` type, sentence case.
- **Items**: 36px rows with an 18px icon, a label and an optional `hy-sidebar__count` or a status dot. The current page has `aria-current="page"`: `glass-control-hover` fill, `ink` label, icon in `accent-text`.
- **Sub-items**: wrap a parent in native `details`; children go in `hy-sidebar__sub`, indented under a `line` rule, without icons. One level only.
- **Foot**: a `glass-2` usage card and the account row (avatar, name, plan) that opens a Menu.

## Rail

`hy-sidebar--rail` is the collapsed form: 64px wide, icons only, each with `aria-label` and a Tooltip. Use it between 720px and 1024px, or when the person collapses the sidebar. Below 720px use a row Dock.

## Don't

- Don't set headings in capitals or wrap counts in pills.
- Don't nest deeper than one level, and don't combine a Sidebar with a Dock.

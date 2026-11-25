# CellList

Grouped rows for settings, menus and any list where each row leads somewhere or holds one control.

## Use

- A group is `div.hy-glass.hy-glass--card.hy-cells`. A `p.hy-cells__title` in `meta` type sits above it, on the field.
- A row is `a`, `button` or `label` with class `hy-cellrow`: 56px at least, 16px side padding, a `line` rule between rows.
- Row anatomy, left to right: an optional 32px `hy-cellrow__icon` tile, `hy-cellrow__text` (the label at 16px, an optional second line in `meta`), an optional `hy-cellrow__value` in `ink-muted`, then exactly one trailing element.

## Trailing element

| Row does | Trailing | Element |
| --- | --- | --- |
| Opens a screen or a sheet | `chevron-right` | `a` |
| Turns something on or off | Switch | `label`, so the whole row toggles it |
| Picks one of a set | A `check` on the chosen row | `button` with `aria-checked` |
| Runs an action | Nothing | `button`; destructive ones take `hy-cellrow--danger` and sit alone in the last group |

## Rules

- The whole row is the target. Never make only the chevron or the switch tappable.
- Three to six rows per group. Order by how often they are used.
- Icon tiles are neutral glass. All rows in a group have one, or none do.
- A switch applies at once. If a change needs confirming, the row opens a sheet instead.

## Don't

- Don't mix navigation and toggles in one row.
- Don't truncate the label to fit a long value. Move the value to the second line.

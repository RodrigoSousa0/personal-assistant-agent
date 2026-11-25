# Button

A pill that starts an action. Glass by default; one `accent` button per view for the thing the screen is for.

## Variants

| Class | Use when |
| --- | --- |
| `hy-btn hy-btn--primary` | The single main action of the view. `accent` fill with a lit top edge, `on-accent` text. |
| `hy-btn hy-btn--tonal` | A helpful second action that deserves a hint of the accent: `accent-soft` fill, `accent-text` label. At most one per view. |
| `hy-btn` | Everything else. `glass-control` fill with a rim. |
| `hy-btn hy-btn--ghost` | Cancel, dismiss, low-priority actions next to a stronger one. |
| `hy-btn hy-btn--danger` | Opens a destructive flow. `danger` text; the confirmation carries the weight. |
| `hy-btn hy-btn--icon` | Icon only. Needs `aria-label` and a Tooltip. |

Sizes: `hy-btn--sm` (32px), default (40px), `hy-btn--lg` (48px). On touch the default grows to 44px.

## Groups

- `div.hy-btn-group` joins buttons into one pill. With `aria-pressed` on each it is a view switch with icons; use it when the options need icons, otherwise use Segmented.
- A split button is a group of two primary buttons: the action, and a chevron that opens a Menu of related ways to do it.

## States

Hover steps the fill; pressed scales to 0.97 with `shadow-press`; focus draws the `focus` ring; `aria-busy="true"` adds a spinner and the label changes tense ("Saving"); disabled uses `ink-disabled`.

## Writing

Start with a verb and say what happens: "Start run", "Save changes". The toast that follows uses the same word. An icon goes before the label; only "opens elsewhere" (`external-link`) goes after.

## Don't

- Don't place two primary buttons in one view, or a primary next to a tonal of equal size without a clear order.
- Don't use a gradient fill or a decorative trailing arrow.

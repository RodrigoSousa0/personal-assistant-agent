# Layout and pages

## Grid and breakpoints

| Viewport | Margin | Columns | Navigation |
| --- | --- | --- | --- |
| Under 720px | `space-4` | 4 | Row Dock at the bottom, or NavBar with icons only |
| 720px to 1023px | `space-6` | 8 | NavBar; Sidebar opens as a sheet |
| 1024px and up | `space-6` to `space-10` | 12 | Sidebar or vertical Dock |

- Gutters are `space-4`. Panels are inset from the viewport edge by the margin, so the backdrop frames them.
- Content max width is 1280px for app screens and 1120px for marketing pages. Reading text stays under 70 characters per line.
- Nothing scrolls sideways at 375px wide. Tables scroll inside their panel.
- Alignment is left. Centre only single short elements: a dialog, an empty marketing hero.

## Page patterns

Name the pattern before building a page.

| Pattern | Structure | Ground |
| --- | --- | --- |
| Dashboard | Sidebar or Dock, greeting on the field, a row of StatCards, one or two panels | Backdrop, glass |
| List | Search and filters on top, one panel holding a DataTable, row actions in a Menu | Backdrop, glass |
| Detail | Title on the field, a main panel, a narrower side panel of properties | Backdrop, glass |
| Form or settings | One column up to 640px wide, groups separated by `space-8`, one Save action | `canvas`, solid surfaces |
| Reading | One column of `body` text, up to 70 characters | `canvas`, solid surfaces |
| Agent workspace | Sidebar rail, a thread panel with the composer under it, a detail column for plan and permissions | Backdrop, glass; code and logs solid |
| Phone home | App bar on the field, one column of cards, a floating tab bar | Backdrop, glass |
| Marketing | NavBar, one hero with `display-xl` on the field, sections `space-16` to `space-24` apart | Backdrop for the hero, `canvas` below |

## Composition

- A view has one job. Lead with it: the primary Button sits top-right, the content it acts on directly below.
- Group with space before lines, and with lines before boxes. Inside a panel, prefer `line` dividers to more cards.
- Cards in a row share a height and a structure. If one card needs different content, it is a different component.
- The greeting or page title may sit directly on the field in display type. Everything else sits on glass or a solid surface.
- Do not fill a gap in the grid with an invented stat or a decorative card.

## Choosing where a task happens

| Task | Surface |
| --- | --- |
| Rename, change one value | Inline, in place, with no layout shift |
| Edit a record | Side sheet, 420px, from the right |
| Confirm something destructive | Dialog that names the thing |
| Several steps | Its own page |

## States every data view needs

1. Loading: Skeletons in the final layout.
2. Empty: an EmptyState with the action that fills it.
3. No results: the query repeated, and "Clear search".
4. Error: what happened and what to do, in place, with a retry.
5. Partial: what loaded, and a line saying what did not.

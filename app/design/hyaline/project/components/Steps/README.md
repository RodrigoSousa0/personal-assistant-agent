# Steps

Where something is in a fixed sequence: a pipeline, a setup flow, an order.

## Use

- `ol.hy-steps` with one `li.hy-steps__step` per stage. Each has a `hy-steps__bar`, a `hy-steps__name` with a state icon, and one line of `meta`.
- The bar is the progress: full and `positive` when done, partly filled in `accent` while running (set `--hy-value` on its `i`), full and `danger` when failed, empty when not started.
- The current step has `aria-current="step"`.

## States

| State | Class | Icon | Meta says |
| --- | --- | --- | --- |
| Done | `is-done` | `circle-check` | What it produced or how long it took |
| Running | none | spinning `loader-circle` | How far along it is |
| Failed | `is-failed` | `circle-x` | Why, in a few words |
| Not started | `is-todo` | `circle` | An estimate, or "Skipped" after a failure |

## Rules

- Three to six steps. Fewer is a Meter; more is a Timeline.
- Each state has its own icon and words. Colour only backs them up.
- For a form wizard the same component works: steps become links back to finished sections.

## Don't

- Don't number the steps as well; the order is already visible.
- Don't use it when the order is not fixed. That is Tabs.

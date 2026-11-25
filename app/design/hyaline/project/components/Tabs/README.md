# Tabs

Sections of one thing, shown one at a time inside a panel.

## Use

- `div.hy-tabs` with `role="tablist"`, `button.hy-tabs__tab` items with `role="tab"`, `aria-selected` and `aria-controls`, and a `span.hy-tabs__bar` for the underline. Panels are `role="tabpanel"`. Call `Hyaline.tabs(root)`.
- The selected tab is `ink` with a 2px `accent` underline that slides between tabs. Others are `ink-muted`.
- Two to six tabs, one or two words each. A count may follow the label in `hy-tabs__count`.
- Arrow keys move between tabs; Tab moves into the panel.
- On narrow screens the list scrolls sideways; it never wraps.

## Tabs or Segmented

Tabs divide the content of a record (overview, metrics, logs). Segmented switches how the same content is shown or filtered (week, month, year). If both appear, Tabs sit above.

## Don't

- Don't use tabs for steps that must happen in order.
- Don't put a form's fields across tabs when they are saved together.
- Don't nest tabs inside tabs.

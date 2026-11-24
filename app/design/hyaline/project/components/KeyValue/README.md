# KeyValue

The facts about one thing, as labelled rows. For a detail page, a Sheet, or the top of a report.

## Use

- `dl.hy-kv` in a panel: `dt` for the label in `ink-muted`, `dd` for the value in `ink`. The label column is about a third of the width, 96px at least.
- Rows are separated by a `line` rule. 14px text throughout.
- A value can be text, a Badge, a link, an identifier in `hy-kbd` with a copy button, or two parts (a value and a muted detail).
- An empty value says so in `ink-muted` ("None yet"). Never leave a dash or a blank.

## Rules

- Order rows by what the person checks first, not alphabetically. Status first.
- Labels are nouns in sentence case, two words at most. No colons.
- Numbers use tabular figures and carry their unit in the value ("640 px").
- If there is one "Edit" for the set, it lives in the panel head. Editable single rows become a form instead.
- More than about ten rows: split into two titled groups.

## Don't

- Don't use a DataTable for one record, or a KeyValue for several.
- Don't right-align values; ragged left labels and left values scan fastest.

# Chip

A small pill you press: a filter that toggles, or an applied filter you can remove.

## Use

- Toggle: `button.hy-chip` with `aria-pressed`. On: `accent-soft` fill, `accent` border, `accent-text` label. Several can be on at once.
- Removable: a `span.hy-chip` holding the label and a `hy-chip__x` button whose `aria-label` says what it removes.
- Chips sit in a wrapping row with `space-3` gaps, in a `role="group"` with a label.
- Labels are one to three words. For a key and a value, write "Dataset: batteries-2026-11".
- Offer "Clear all" as a ghost button after two or more applied filters.

## Chip, Badge or Segmented

| | Pressable | Means |
| --- | --- | --- |
| Chip | Yes | A filter or choice the person controls |
| Badge | No | A status the system reports |
| Segmented | Yes | Exactly one of a few views |

## Don't

- Don't use chips for static metadata. Plain text is enough.
- Don't use a chip as the page's main action.

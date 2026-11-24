# Field

A labelled text input with optional help, error, unit, reveal and counter.

## Use

- Wrap in `hy-field`: a visible `hy-field__label` (a real `label for`), the `hy-input`, then `hy-field__help` or `hy-field__error`.
- Inputs are 44px tall, `radius-md`, `glass-control` fill with a `line-strong` boundary, so the control is findable at 3:1 on any glass.
- The placeholder shows an example or format in `ink-muted`. It never replaces the label.

## Extras

| Need | Markup |
| --- | --- |
| Search | `div.hy-search` with a leading `search` icon, pill radius, optional `hy-kbd` hint |
| A unit | `div.hy-affix` with `span.hy-affix__unit` after the input ("per step", "GB") |
| A secret | `div.hy-affix` with a ghost icon button (`hy-affix__btn`) that toggles `type` and its own `aria-label` between "Show" and "Hide" |
| A length limit | `hy-field__row` with the label left and a live count right ("58 of 280"); the count turns `danger` at the limit |
| Several lines | `textarea.hy-input` |

For numbers with small steps use NumberStepper; for codes use PinInput; for lists of values use TagInput.

## Validation

Validate on blur, clear the error as soon as the value is valid, set `aria-invalid` and `aria-describedby`. Say what to enter: "Enter a number from 1 to 500."

## Don't

- Don't put decorative icons inside inputs, and don't size input text below 16px.
- Don't disable the submit button to signal errors.

# Meter

How much of something is used or done.

## Forms

| Form | Use for | Markup |
| --- | --- | --- |
| Bar | Continuous progress or usage | `hy-meter` with a head (label left, value right) and a `hy-meter__track` holding a `hy-meter__fill`; set `--hy-value` from 0 to 1 |
| Segments | A count of discrete things, up to about 20 | One block per item; done items in `accent`, flagged items in `warning` |
| Ring | A share of a whole, next to a `stat` | `svg.hy-ring` with `pathLength="100"` and `stroke-dasharray="38 100"` |
| Gauge | A reading against a scale with zones | See Gauge |

## Rules

- Always print the value as text beside the picture.
- Bars get `role="progressbar"` with `aria-valuenow`, `aria-valuemin`, `aria-valuemax` and a label; segments and rings get `role="img"` and a label that states the numbers.
- Tone: `accent` by default, `hy-meter--positive` for good news, `hy-meter--danger` past a limit, with the label saying so ("Disk almost full").
- The fill scales with `transform`, so value changes animate over `dur-slow` without layout.

## Don't

- Don't use a meter for a value with no maximum. Use a StatCard.
- Don't leave an indeterminate bar running past ten seconds without saying what is happening.

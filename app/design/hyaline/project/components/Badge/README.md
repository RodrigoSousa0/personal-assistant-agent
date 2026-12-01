# Badge

One or two words of status next to a record.

## Tones

| Class | Token | Mark | Means |
| --- | --- | --- | --- |
| `hy-badge--positive` | `positive` | dot | Done, healthy, online |
| `hy-badge--info` | `info` | dot | In progress, neutral notice |
| `hy-badge--warning` | `warning` | diamond | Waiting, needs attention soon |
| `hy-badge--danger` | `danger` | square | Failed, blocked, overdue |
| `hy-badge` | `ink-muted` | dot | Inactive, archived |
| `hy-badge--accent` | `accent-text` | dot | New, highlighted by the product |

Each tone has its own mark shape as well as its colour, and every badge carries a word, so status survives colour blindness and greyscale.

## Use

- Text in `meta` type, sentence case, a state not an action: "Finished", not "Finish".
- Fill is the tone at 14% over the surface; text is the tone itself, which holds 4.5:1 on every glass and solid ground.
- `radius-xs`. Badges are not pills.

## Don't

- Don't wrap plain metadata (dates, authors, sizes) in badges.
- Don't use a badge as a button.
- Don't use `accent` for status. It means action.

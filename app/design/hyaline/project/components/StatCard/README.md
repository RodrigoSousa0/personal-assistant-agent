# StatCard

One number that matters, with its label and what changed. The cards share a material, not a shape: the shape follows what the number needs.

## Shapes

| Shape | Use for | Structure |
| --- | --- | --- |
| Hero | The one number the screen is about | Tall, spans two rows: label and context, the value in `display` type, an area sparkline. May take `hy-spot`. |
| Standard | Supporting numbers | Label with a 28px icon disc, value in `stat` type, one line: a Meter or a sentence of `meta`. |
| Strip | A status that reads as a sentence | Wide and short: label, a `title` sentence, a delta and one small action. |

Use one hero at most. Do not make every card the same size out of habit.

## Rules

- `hy-glass hy-glass--card hy-card` on the backdrop, or `hy-glass--2` inside a panel.
- A delta is `hy-delta hy-delta--up` or `--down`: arrow, amount and a word ("up", "over plan"). Never colour alone.
- Values use tabular figures; the unit lives in the label.
- Sparkline: `svg.hy-spark` with one stroked path in `accent`, optionally a `hy-spark__area` path under it in `accent-soft`. `role="img"` with a label that says what the line does.

## Don't

- Don't show more than four numbers in one row.
- Don't put icons in coloured circles. The icon disc is neutral glass.
- Don't invent a stat to fill a gap in the grid.

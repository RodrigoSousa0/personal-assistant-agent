# Timeline

What happened, in order, on one thing: a run, an order, an agent's work.

## Use

- `ol.hy-timeline` in a panel. Each `li.hy-timeline__item` is a three-column row: a 28px icon disc, `hy-timeline__body`, and a `time` in `hy-list__meta`.
- A `line` rule joins the discs. The last item has none.
- Body: the first line says what happened, with the key words in medium weight. An optional second line in `secondary` gives the reason or the result. A row may hold one small action or an artefact name in `hy-kbd`.
- Newest first for a live feed; oldest first when it tells the story of something finished.

## Icon disc

Neutral glass by default. Tone only when the event is a state: `--info` with a spinner for "happening now", `--positive` for a completed step, `--warning` for something that needs a look, `--danger` for a failure. The words still say which.

## Rules

- Times are relative in the last day ("Now", "03:14"), dates after that.
- Group quiet events ("12 checkpoints saved") rather than listing each.
- More than about 20 rows gets a filter and a "Show earlier" button, not endless scroll.

## Don't

- Don't use a timeline for steps that have not happened. That is Steps.
- Don't alternate items left and right of the line.

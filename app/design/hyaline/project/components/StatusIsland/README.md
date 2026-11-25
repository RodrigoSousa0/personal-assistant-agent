# StatusIsland

A pill in the top bar that reports work happening in the background and opens into the list of tasks.

## Parts

- `button.hy-glass.hy-island__pill`: a 20px progress ring, the most important task in a few words ("Training v6, 62%"), and a count of the rest ("2 more").
- `div.hy-glass.hy-glass--3.hy-island__panel`: one row per task with its state icon, name, progress or result, and one action (Cancel while running, Open when done).
- `Hyaline.disclose(pill, panel)` opens it from the pill's centre with materialise and closes it on Escape.

## Behaviour

- The pill only exists while there is something to report. When the last task finishes it shows the result for 5 seconds, then leaves.
- Running tasks sort first, then failures, then finished ones. A failure turns the ring `danger` and the pill text says which task failed.
- Progress updates change the ring and the text in place. Nothing bounces or pulses to ask for attention.
- The pill is a status region: announce a finished or failed task politely, not every percent.

## Use it for

Uploads, exports, training runs, syncs: anything that outlives the page it was started on. Results the person is waiting on belong in a Toast instead.

## Don't

- Don't show more than one island, and don't put navigation in it.
- Don't keep finished tasks in the panel after the person has opened them.

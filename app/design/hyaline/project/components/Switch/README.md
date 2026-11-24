# Switch

An on/off setting that takes effect immediately, with no save step.

## Use

- A `button` with `role="switch"`, `aria-checked` and `aria-labelledby` pointing at its label. Call `Hyaline.toggle(el, onChange)`.
- The label states the on condition as a full phrase: "Email me when a run finishes". One line of `hy-meta` help below when the consequence is not obvious.
- Label on the left, switch on the right, in a `hy-check-row`.

## States

Off: `glass-control` track with a `line-strong` boundary and an `ink` thumb. On: `accent` track, `on-accent` thumb, moved 18px. State is carried by position and by fill, never by colour alone.

## Motion

The thumb is the one piece of chrome allowed a little life: in React use `spring.carry` on the thumb's layout animation. In CSS it eases over `dur-base`.

## Don't

- Don't use a switch when the change needs a Save button. Use a checkbox in a form.
- Don't write labels as questions.

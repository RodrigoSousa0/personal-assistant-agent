# SlideToConfirm

A handle dragged across a track to start something physical or expensive: deploying to a robot, starting a paid job, unlocking a device.

## Use

- `div.hy-slide` holding `span.hy-slide__fill`, `span.hy-slide__label` and `button.hy-slide__thumb` with `role="slider"`.
- `Hyaline.slide(root, onDone)` handles the drag. Past 92% it completes; released earlier, the handle returns on the `carry` spring, the one place a little overshoot is allowed because the handle is a thrown object.
- The label fades as the handle covers it. On completion the handle turns `positive` with a check, and a status line says what is now happening.
- Keyboard: Enter or Right arrow on the handle completes it.

## Rules

- Put the consequences in a sentence above the track, not inside it. The track label is three words: "Slide to deploy".
- Always pair it with a Cancel that needs no gesture.
- One per view, and only for actions with an effect outside the screen.

## Don't

- Don't use it for deleting data. Deletion uses HoldButton or a Dialog.
- Don't auto-complete it on a tap or a short flick.

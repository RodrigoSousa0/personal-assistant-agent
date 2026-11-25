# PinInput

One box per character for short codes: pairing, two-step sign-in, a room code.

## Use

- `div.hy-pin` with `role="group"` and a label, holding one `input maxlength="1"` per character. `Hyaline.pin(root, onDone)` wires it.
- Typing moves to the next box; Backspace in an empty box moves back; pasting a whole code fills every box.
- The first input takes `autocomplete="one-time-code"` so phones can offer the code from a message.
- Split six characters three and three with `span.hy-pin__gap`. Use `inputmode="numeric"` for digits.
- `onDone` fires when every box is filled. Submit straight away; do not add a button for a code that has one right answer.

## States

A wrong code clears the boxes, returns focus to the first and says why underneath: "That code has expired. Enter the new one." An accepted code shows a `positive` line before moving on.

## Don't

- Don't use it for anything longer than eight characters or anything the person chose themselves. That is a Field.
- Don't mask the characters. A one-time code is not a password.

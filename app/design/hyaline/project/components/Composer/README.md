# Composer

The message box for talking to an assistant or agent.

## Use

- `form.hy-glass.hy-composer`: a borderless auto-growing `textarea` on top, a `hy-composer__bar` below with tools on the left and send on the right. `radius-xl`.
- Left of the bar: attach (ghost icon button), the model picker (a Chip that opens a Menu), and Chips for the context or tools in use (`aria-pressed`).
- Right: optional dictation, then the send button, the view's one `accent` control, icon-only with `aria-label="Send message"`.
- While a reply is streaming, send becomes "Stop generating" with a square icon. Keep the text box usable.
- Enter sends, Shift Enter adds a line. Say so once in `hy-meta` under the box.
- Suggestion Chips sit above the box on an empty thread and disappear after the first message.
- The placeholder says what can be asked, in the product's words.
- Add `hy-spot` so the surface catches the pointer; it is the one element on the screen people aim at.

## States

Empty: send is disabled. Focused: the whole composer takes the `focus` ring. Over the limit: a count in `danger` under the box and send disabled. Offline: a Banner above, drafts kept.

## Don't

- Don't clear the box if sending fails. Keep the text and show the error.
- Don't hide the model or the tools in use. People need to know what will answer.

# Thread

A conversation with an assistant: the person's messages, the assistant's replies, and what the assistant did to get them.

## Use

- `div.hy-thread` with `role="log"` and `aria-live="polite"`, inside a panel. Messages are `hy-msg` rows, `space-5` apart.
- The person's message: `hy-msg hy-msg--user`, right-aligned in a `glass-control-hover` bubble, at most 72% wide.
- The assistant's reply: a 28px `accent` mark on the left, then plain `body` text on the panel, with no bubble. Up to 68 characters per line.
- Tool use: a `details.hy-tool` row above the text it produced: icon, a past-tense summary ("Compared 2 runs"), the duration, and the call and result inside in `code` type. Closed by default.
- Under a finished reply, quiet actions: Copy, Try again.
- While waiting, show `hy-typing` with `role="status"` and a label. It is a functional loop; under reduced motion the dots stay still.
- Streamed text appears as it arrives. Do not animate each word.

## Rules

- The assistant never speaks in a bubble and the person never speaks outside one. That asymmetry is how the thread is read at a glance.
- Numbers, names and results the assistant found are bold once, where they answer the question.
- If a tool fails, the row says so in `danger` with what was tried. The reply still explains what happened.
- Keep the Composer pinned to the bottom of the thread's panel or the viewport.

## Don't

- Don't hide tool calls. Showing the work is what makes the answer checkable.
- Don't give the assistant a face or a mood.

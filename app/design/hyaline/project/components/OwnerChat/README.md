# OwnerChat

The conversation between the assistant and the one person it works for. Unlike a chatbot, the assistant often speaks first: it reports something it noticed, proposes a change, and the owner approves, declines or corrects it in a word.

## Anatomy

- App bar: the assistant's mark, its name, a status line ("Watching 4 sources") with a dot, and a button to sources and memory.
- Assistant messages are plain text on the field, no bubble. A proposal carries a compact card inside the message: a label, an Expiry, and a two-row Change table.
- Owner messages sit right, in a bubble.
- A memory line appears when something was learned: a small brain icon and "Remembered: …, from you". It is the visible proof that a correction stuck.
- Quick answers under the last proposal: "Approve this change", "Not now", "That's wrong". 44px tall.
- Composer at the bottom with one send button.

## Rules

- The assistant opens with the fact, then the consequence, then the proposal. Three short sentences at most before the card.
- Every proposal can be answered with one tap. Typing is for corrections and questions.
- A correction is acknowledged by restating the corrected fact and showing the memory line. It never argues with the owner about the owner's own life.
- "That's wrong" asks what is wrong; it does not guess.
- After a tap the quick answers are replaced by one status line saying what happened.
- Quiet by default: one message per obligation, no follow-up nagging. Unanswered proposals expire and move to the DailyDigest.

## Motion

Typing dots while it prepares, then the reply and quick answers rise 8px over 200ms, 80ms apart. Nothing else moves.

## Don't

- Don't use emoji, praise or small talk in assistant messages.
- Don't put more than one proposal card in a message.

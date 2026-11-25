# ActionReceipt

The proof left behind after the assistant changes something: what changed, where, what allowed it, and the result of reading it back. An action is not finished when it is sent; it is finished when the check passes.

## Anatomy

1. Head: positive check, the outcome as a title, "Done at … and checked at …", and a Badge.
2. A Change table with the values before and after.
3. A dashed rule, as on a paper receipt.
4. KeyValue: where (system and how many items), allowed by (the approval or the standing permission, and that it was used once), read back (what the source shows now), receipt (a short id in a `kbd`).
5. Actions: "Undo" with the time until which it works, and "Why this?" to the RunTrace.

## States

| Badge | When |
| --- | --- |
| Acted (info) | Written, not yet read back |
| Verified (positive) | Read back and it matches |
| Differs (warning) | Read back and it does not match; the row says what was found |
| Failed (danger) | The write did not happen; nothing changed |
| Undone (neutral) | Reverted by the owner |

## Rules

- One receipt per write. It is written once and never edited; an undo is a new receipt that points to this one.
- "Allowed by" is never empty.
- "Differs" is shown to the owner at once, in chat and in the DailyDigest. It is the case this component exists for.
- Undo states its limit in words. When it can't be undone, the button is absent and the line says so.

## Don't

- Don't show a receipt as a Toast only; it must be findable later.
- Don't hide the receipt id; support and debugging start from it.

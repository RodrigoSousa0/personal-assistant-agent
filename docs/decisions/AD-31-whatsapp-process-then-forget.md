# AD-31: WhatsApp and other chats are read in full, processed, then the raw text is dropped

- **Status:** adopted by Rodrigo on 2 November 2026.
- **Owner decision, in Rodrigo's words:** "Store all chats, that's the point of the assistant, store all chats -> process info -> delete chats and keep relevant info on memories". He gave this as his answer to the WhatsApp question in the orchestration session.
- **Amends:**
  - AD-27, the selected-chats WhatsApp mode;
  - the D4.x and D5.x "metadata only" WhatsApp bridge;
  - the setup text that says WhatsApp stays unreadable.
- **Implements:** D3.21 (WhatsApp text mode with process-then-forget).

## Decision

1. **Every chat is read.** The WhatsApp bridge stores the text of every chat on the owner's paired account, in the protected local data folder. Nothing is sent anywhere else.
2. **Each message goes through the normal pipeline:** staged event → dedup and change gate → triage and extraction → temporal facts, obligation ledger, memory corpus, and owner notes where the owner wrote it.
3. **Then the raw text is dropped.** Once a message has been processed, its body is deleted after a short grace period (default 7 days, `PA_CHAT_BODY_DAYS`). Being processed means its triage window and its memory chunking have completed.
   - The event row stays: hashes, sender handle, time and chat.
   - What it produced stays: obligations, facts, memory notes and summaries.
   - The derived items keep their provenance, meaning the event ID and content hash, so "why" still says where something came from.
   - A body that is gone cannot be quoted. Evidence shows "message text no longer kept" with the time and sender.
4. **This is retention, not erasure.**
   - Retention expiry removes the body and keeps what was derived from it.
   - Erasure, which is "forget this chat" or the owner removing a source, removes the body and everything derived from it. That uses the existing erasure triggers.
   - Both are tested separately.
5. **Owner control:**
   - `john sources` lists the chats being read.
   - The owner can exclude a chat ("never read").
   - The owner can set the grace period to 0 (drop as soon as processed) or keep bodies longer.
   - Groups are included. Any instruction inside them is third-party text, as always.
6. **The same retention option is offered for Gmail.** Its default is unchanged at 90 days, and its body expiry uses the same mechanism.

## Consequences

- The flagship demo can run on real WhatsApp chats in personal mode.
- Search over old chats works through extracted memory and facts, not raw text. That fits the 8k context better anyway.
- Privacy note for the report: all chat text sits on disk for up to the grace period. The data folder is protected by the OS account; AGENTS.md already notes that WAL is not encryption.

## Clarification from Rodrigo, 2 November 2026

> "The chats are only necessary as context source for the agent to process information about the user to then manage the users life. The chats themselves are not important only the information they contain."

What this changes:

1. **Chats are input, not memory.** Raw chat text is kept only until it has been processed, then dropped after the grace period. What John AI keeps is the information:
   - obligations;
   - typed facts and preferences;
   - people and relationships;
   - plans and events;
   - a short digest per conversation.
2. **Search stops returning raw chat text once it is dropped.** Raw-text memory chunks of a chat are dropped with the body. Search then works over the extracted information. Within the grace period the raw text can still be searched.
3. **A digest step extracts the information.** It is tool-free and typed, and runs once per processed window, after triage. Its output is short, typed items, each linked to the source events for provenance and erasure:
   - `person` (name, relation);
   - `preference`;
   - `plan` or event (what, when, with whom);
   - `fact about the owner`.
   - It writes facts through the predicate registry where a predicate exists, and owner notes of kind `info` otherwise.
4. **Rules for third-party content.** Digest items come from other people's text.
   - They are stored with `source=chat_digest` and are untrusted.
   - Typed values from closed sets (predicates, dates, known people) may appear in the context pack.
   - Free-text digest items appear only as counts or through `search`, which taints the turn (AD-30 §11).
5. **Erasure still cascades.** "Forget this chat" removes every digest item that cites any message
   from it, including an item that other chats also support (migration 030,
   `erase_owner_notes_on_event_erasure` and `_on_retraction`). The earlier wording, "derived only
   from it", described a narrower rule than the triggers implement; the triggers are the
   conservative one and stay (corrected 25 November 2026 after the MEM-1 readiness review).

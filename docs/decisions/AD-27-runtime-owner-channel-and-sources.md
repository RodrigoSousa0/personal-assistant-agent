# AD-27 — Runtime supervisor, owner channel and source hardening (D2/D3 review)

- **Status:** adopted by Rodrigo on 26 October 2026, after the D2/D3 plan review (plan-reviewer
  agent, report summarized in `docs/delivery/status.md`).
- **Amends:**
  - D2.4/D2.5 (no runtime process; restore gaps);
  - D3.1–D3.5 (no wiring, poison stalls, owner-channel path);
  - provider behaviour items 1–6;
  - H-6 (deletes invalidate dependents);
  - AD-16 (deletion manifest).

**AD-30 / AD-31 note (2 November 2026).** Three statements below are amended; the rest stands.
- **Chat routing.** The owner channel hands every non-command turn to one tool-calling chat agent
  (AD-30 section 2) instead of regex and phrase routing. Slash commands, IDs and button callbacks
  stay code-parsed.
- **Approvals.** "Approvals stay typed commands" no longer holds for every case. A calendar create,
  move or delete asked for in an authenticated owner chat turn runs directly; a turn that read
  third-party text, or a delete of an event with guests, asks with one Yes/No button. John AI's own
  background proposals ask with a Yes/No button that maps to the exact action ID, payload hash and
  nonce. The typed `/approve` line keeps working (AD-30 sections 5.2 and 12.2).
- **WhatsApp storage.** "Read-only source" and "selected chats" are amended by AD-31: every chat on
  the paired account is read in full and processed, and the raw text is dropped after
  `PA_CHAT_BODY_DAYS` (default 7 days). Metadata-only bridge storage is retired. The owner can
  exclude a chat. Telegram stays the control channel (the paused D3.19 self-chat brief is unaffected).

## Owner decisions (26 October)

1. **Control channel.**
   - The CLI (`pa inbox`, `pa status`, `pa approve`, `pa deny`) is the testing channel and the
     permanent fallback.
   - **WhatsApp is the target control channel and gets priority.** The live Neonize bridge is
     built and probed first.
   - **Fallback trigger.** If WhatsApp proves too complicated or unstable, the official
     Telegram Bot API replaces it as the remote channel. Too complicated or unstable means any
     of: pairing fails on Windows; the account is restricted; reconnects lose or duplicate
     messages in the probe.
   - Approvals stay typed commands carrying the exact action ID, payload hash and nonce on every
     channel.
2. **Provider deletes and revokes retract.** The message stays in history for audit until
   normal retention, but it is never retrieved or used again. Obligations citing it are
   flagged, and pending actions based on it are cancelled. The owner's own erasure (forget,
   erase) still deletes the text.
3. **Gmail first sync is bounded to the last 90 days**, and Promotions and Social are excluded
   by a code-owned query (part of the query fingerprint). Older mail is a visible coverage gap.
4. **Google OAuth stays in Testing.** Publishing needs a public home page and privacy policy
   URL. The runtime tracks consent age, warns the owner before the 7-day expiry and marks the
   sources stale after it; `pa google consent` renews.

**Update, 27 October (Rodrigo):** there is no spare WhatsApp number.

- **Telegram (official Bot API) is the control channel now.** CLI remains the fallback.
- **WhatsApp is linked to Rodrigo's main account as a read-only source.** It is used for the probe
  first, with replies disabled, never as the control channel.
- **Minimal-reply mode.** Bot-chat content is not end-to-end encrypted, so the Telegram channel
  offers a mode that sends counts and IDs only.
- **Telegram pairing** binds one Telegram user ID and one private chat with a one-time code,
  which implements item 2's pairing ritual for this channel without a schema change (slice D3.13).

## Adopted improvements

| # | Change | Why |
|---|---|---|
| 1 | **`pa run` supervisor**: one process holding the instance lock runs per-connection sync loops (jitter, exponential backoff), the triage worker, reminder delivery and the owner-channel loop; `pa sync --now`; per-connection sync state (last attempt and success, failure category, consecutive failures, next due, quarantined count) shown in `/status` | nothing runs the built parts today; freshness becomes visible |
| 2 | **Owner-channel loop separate from batch sync**: the control chat is read in memory from the bridge (never staged or stored as source text), routed, handled with full services, and replied to through `notify_owner`; the control chat is refused in `selected_chats`; device-bound **pairing ritual** (`pa channel pair` code, then `/pair <code>`) replaces the configured handle | commands need seconds, not batch latency; removes phone vs LID handle ambiguity |
| 3 | **Poison quarantine**: a per-item failure becomes a quarantined record (provider ID, revision, category, hash, no content); publication isolates each event, so one conflict cannot roll back the batch; the cursor advances; `/status` shows the quarantine count and oldest gap; over-cap rebuilds narrow scope explicitly | plan 24.8 and backlog lines 446, 1043; today one bad item stalls a source forever |
| 4 | **Event flags as columns** (`from_me`, `forwarded`, `quoted_message_id`); the WhatsApp in-body header is removed | removes header spoofing, offset and limit bug classes |
| 5 | **Route events by kind before windows**: calendar changes go to the projection, deletes and revokes to retraction, and only messages and emails reach triage | H-6; fewer 4B calls |
| 6 | **Per-object current-revision head** (`source_heads`) set in publication order; a delete is a head | backs the revision-authority claim; home for retraction |
| 7 | **Gmail scale**: 90-day window and category exclusion; bounded concurrency (5–8) for `messages.get`; one `getProfile` per rebuild; replay `labelAdded`/`labelRemoved` | measured 0.18 s per message; the 10,000-item cap |
| 8 | **Backup and restore**: `pa backup create|verify|restore` (SQLite online backup API, manifest); restore rotates the identity and enters recovery; an **external append-only deletion manifest** of keyed hashes of forgotten identities, reapplied on open, restore and intake; `Outbox.reconcile` documented as allowed during recovery (read-only); action target-connection column for holds | D2.4/D11.1 gaps; same-directory restore; AD-16 |
| 9 | **Seeded simulation tests** of sync and publication (stdlib `random`, seed in the test ID) under `tests/recovery/`: random interleavings, crashes at every transaction boundary, provider faults; invariants: nothing lost or duplicated, cursor never ahead, no staged text left behind, erasure never resurrected | example tests missed the poison loop |
| 10 | **Small fixes**: `/status` and `/why` ignore expired approvals; a public `record_owner_command_event`; a dedicated owner-note evidence type for `/correct`; prune `owner_command_receipts`; the import-client display shows a useful ID fragment | review findings |
| 11 | **Plan and doc sync**: the D3 verification paths, stale `operations.md` lines, traceability statuses | readiness |

## Rejected

- **SQLCipher:** a different SQLite build on Windows, and it breaks the engine check.
- **Body-only column encryption:** the FTS tables would still hold the plaintext.
- **Continuous WAL shipping:** it multiplies the erased-data problem.
- **Loopback web or toast approvals:** local attack surface; a new trusted channel.
- **Cloud push (Pub/Sub, webhooks):** not local.
- **Hosted fallbacks.**

Crypto-shredding with per-connection keys stays a post-17-November candidate.

## Build order

1. **WhatsApp live bridge** (D1.4w, with epoch) and the **owner-channel loop with CLI and
   pairing** (D3.8). These are the owner's priority.
2. Orchestrator contract v1.7 and migrations after 016 and 017 merge: quarantine,
   `source_sync_state`, `source_heads`, event flag columns, action target connection.
3. **Quarantine** (D3.9), then the **runtime supervisor** (D3.7).
4. **Gmail scale** (D3.10), **backup and deletion manifest** (D2.8/D2.9), **events by kind and
   retraction** (D3.12), **simulation tests** (T1), **doc sync**.

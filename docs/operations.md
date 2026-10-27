# Operations

How the assistant starts, recovers, erases and fails, as implemented on this branch. Everything
here is **fixture mode** unless stated otherwise: personal mode stays refused until the storage
gate passes (encryption at rest, data-directory ACL, Credential Manager round trip).

## Start-up order

A worker or command that owns the database must, in this order:

1. Hold exclusive instance admission (one process per database; `pa.ops.fixture.fixture_replay_lock`
   for fixture replays).
2. Open and migrate the database (`pa.db.store.open_store`). A database written by newer code is
   refused before any row is read.
3. Recover interrupted work, never resume it blindly:
   - `pa.agents.runtime.recover_interrupted_specialist_claims(store, ctx)` retires specialist
     claims left `pending` by a killed process. The episode cannot resume; another episode for
     the same obligation can. Budget counters are never reset.
   - `pa.actions.outbox.Outbox(store).recover_in_flight(ctx, now)` turns every dispatch attempt
     without an outcome into `unknown`. An `unknown` action is never dispatched again by code; only
     `Outbox.reconcile` with exactly one matching provider record can confirm it.
4. Start workers (reminder delivery, learning reviews).

`pa fixture g1` and `pa fixture g2` call step 3 on a fresh database to show the order. No
long-running worker process exists yet; a real scheduler is a later integration task.

## Effects and owner decisions

- Every external effect is an `actions` row created by `ActionService.propose` and sent by
  `Outbox.dispatch`. There is no other path, no payment capability and no model-chosen recipient.
- Owner notices (`notify_owner`) go only to the configured owner control chat and are automatic.
  Calendar moves need an exact owner approval: `/approve <action-id> <payload-hash> <nonce>` from
  the configured owner on the control chat; "yes", forwarded, quoted, edited or replayed messages
  never approve. Approval expires after 10 minutes (`pa.actions.policy.APPROVAL_LIFETIME`).
- Outcomes: `confirmed` (with a receipt), `known_not_sent` (provably nothing happened; owner
  notices may retry as a new attempt of the same intent; calendar moves need a new proposal),
  `unknown` (never retried; reconcile or resolve with the owner).
- A denied exact payload is remembered (`rejection_controls`): the same proposal is refused until
  its payload materially changes.
- The assistant's own sent messages are recognised by stored provider message IDs
  (`sent_messages`), not by the transport's `from_me` flag.
- An obligation closes only on the receipt its closure predicate names
  (`ObligationService.close_on_receipt`); today only a calendar readback can close a meeting.
  Bookings, payments and submissions stay open: their verifiers do not exist yet.

Known limitation: the approval-request notice is itself a stored action, so the clear nonce is
stored in its payload (see `docs/slices/G1-G2-gate-replays.md`).

## Erasure and forget

- `pa.db.retention.erase_event_body` erases one source event; forgetting a connection erases all
  of its events. Triggers in migrations 004, 007, 010, 011 and 012 remove or redact derived facts,
  aliases, pages, preparations, obligation text, cached model output, undispatched action payloads,
  learned procedure bodies (and suspend their active pointers) and learning events.
- Obligation text redaction does not change the obligation's revision; `obligation_redactions`
  records it (`ObligationService.redactions`).
- An obligation whose evidence was erased can still be **cancelled** by a later retained source
  message; linking or reopening it fails closed.
- Copies already delivered outside the database (a sent notice, a calendar change) cannot be
  retracted.
- `PRAGMA secure_delete` is on for every connection, and erasure ends with a WAL checkpoint. When
  an open reader keeps the checkpoint busy, the durable flag `maintenance_flags.
  wal_checkpoint_pending` is set (`Writer.checkpoint_pending()`); the next successful checkpoint or
  a clean close clears it. Until then pre-erasure bytes may remain in the `-wal` file.

### One-time VACUUM after upgrading an older database

`secure_delete` only scrubs pages freed **after** it was switched on (migration 010). A database
created before schema 10 can still hold erased text in pages freed earlier. After upgrading such a
database, run once, with no other process using it:

```powershell
uv run python -c "import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); c.execute('VACUUM'); c.close()" <path-to-db>
```

Fixture databases can simply be recreated. Take a verified backup first for any database you
intend to keep; never restore a backup that predates an erasure (plan 24.7).

## Personal procedures (skills)

- No `skill_learning_policy` row means learning is off. `development` mode allows learning,
  validation and activation; `frozen` (promotion, pilot, final runs) denies every catalog write;
  `paused` stores lessons but neither reviews nor activates. `disable` is allowed from an owner
  channel in `paused` or missing policy.
- Action-bearing procedures cannot be activated in this slice (they fail closed).
- Episodes pin exact versions; an activation affects later episodes only. Known limitation: an
  episode that pinned nothing is remembered only in process memory (a schema follow-up).
- `LearningService.reconcile_feedback(ctx)` records lessons a crashed feedback hook missed.

## What is not operational yet

(Partly superseded by the `pa run` and D3.14 sections below.) No live source adapter (WhatsApp,
Gmail, Calendar, Leho, bank), no real owner-channel transport,
no scheduler process, no backup/restore drill, no recovery generation (H-10), no personal-mode
admission on any machine. See the handoff table in `docs/delivery/status.md`.

## Google read-only probe (owner steps, D1.4)

`pa probe gmail` and `pa probe calendar` read your own mailbox and calendar once, count and
measure, and print a report with no content in it. They need a Google Cloud OAuth client that you
create in **your own** project; nothing account-specific is stored in this repository. Everything
below uses placeholders: the client, the tokens and your address exist only in the Windows
Credential Manager and on your command line. Personal mode is still refused until encryption
passes, so the probes store no message or event text anywhere.

1. In the Google Cloud console, open `<your-google-cloud-project>` (create one if needed).
2. Enable the **Gmail API** and the **Google Calendar API** for that project.
3. Configure the OAuth consent screen. Add `<your-gmail-address>` as a test user while the app is
   in Testing status. Add only the scopes `gmail.readonly` and `calendar.readonly`.
4. Create credentials: OAuth client ID, application type **Desktop app**. A "Web application" client
   is refused by the import command. Download the JSON as `<path-to-client_secret.json>`.
5. Import it (stores the client ID and secret in the Credential Manager, prints only the last six
   characters of the ID):

   ```powershell
   uv run pa google import-client <path-to-client_secret.json>
   ```

   Delete the downloaded file afterwards.
6. Consent in your browser. The command opens Google's consent page, listens once on
   `127.0.0.1` on a random port, and stores the refresh token in the Credential Manager. It
   prints the granted scopes and the first access-token expiry, never a token:

   ```powershell
   uv run pa google consent
   ```

   It refuses, and stores nothing, if Google grants anything other than exactly the two read
   scopes (for example because you unticked one on the consent screen, or a write scope appears).
   If that happens, remove the app's access at your Google account's third-party access page and
   consent again.
7. Run the probes (no Ollama or GPU involved):

   ```powershell
   uv run pa probe gmail
   uv run pa probe calendar
   ```

   A successful run writes its JSON report to `<data_dir>/probes` (outside the repository) and
   prints it. `--out <folder>` picks another folder, but one inside the repository working tree is
   refused, and `docs/probes/gmail-*.json` and `docs/probes/calendar-*.json` are git-ignored as a
   second guard. A failed run is printed and not written.

What the report holds: granted scopes (no account identifier, not even a hash: a hash of an
address is guessable); items counted in the
first two pages (Gmail pages are 25 messages to bound the fetches); whether an incremental token
was obtained; the deliberate expired-cursor check (`history_expired` for Gmail `startHistoryId=1`,
`sync_token_expired` for a made-up Calendar sync token; `no_error` means the provider still
accepted it and the mapping was not exercised); page seconds; and the newest item's age in hours.
Calendar issues its sync token only on the last page, so a long calendar reports
`incremental_token_obtained: false` with `last_page_reached: false`; that is not a failure.

Expected failures, all typed and without response bodies: `permission_denied` with "consent
expired or revoked; run pa google consent" (also what a Testing-status project causes after about
seven days, because Google then expires the refresh token); `rate_limited`; `source_unavailable`.
Nothing retries on its own. To revoke access, remove the app in your Google account and delete the
four `google_*` entries for service `personal-assistant-agent` in the Credential Manager.

## Backup, restore and the deletion manifest (D2.4, D11.1; AD-27 item 8)

```powershell
uv run pa backup create --db <pa.db> [--dest <folder>] [--keep 7]
uv run pa backup verify <backup>.db
uv run pa backup restore <backup>.db --db <pa.db>
```

- **Create** takes a consistent snapshot with SQLite's online backup API (the running writer is
  never blocked) into `<data_dir>\backups` by default, as `<stamp>.db` plus `<stamp>.manifest.json`
  (schema version, instance ID, SHA-256, `created_at`, the deletion manifest's highest sequence
  and the per-connection cursor versions; IDs and hashes only). A folder inside any repository
  working tree is refused. Only the newest 7 are kept, because every older backup still holds text
  the owner may since have erased. There is no encryption beyond the encrypted volume, and no
  scheduled backup until the runtime supervisor exists.
- **Verify** checks the hash, opens the copy read-only, runs `integrity_check` and refuses a schema
  newer than the code. It prints warnings (exit code still 0) when the deletion manifest's key was
  replaced or the manifest is behind the backup.
- **Restore** is refused while another process holds `<pa.db>.instance.lock` (the future `pa run`
  must hold that same lock for its whole life). It builds the restored copy next to the live
  database: new instance ID, deletion manifest reapplied, recovery entered with reason `restore`
  (restored approvals expire, holds apply, notices pause). Only then are the identity file and the
  database renamed into place. Review with `pa recovery status`; release holds one obligation or
  connection at a time. The live database it replaces is not kept: it is not a backup.
- **Deletion manifest.** `<data_dir>\deletion-manifest.jsonl` is append-only JSON lines: a sequence,
  a kind (`event_erased`, `connection_forgotten`, or `key` for a key epoch), an HMAC-SHA256 of the
  identity and a time. No plaintext identifier is written. The HMAC key is random per install and
  lives in the Credential Manager (`deletion_manifest_key`). An entry is appended after the
  database erase commits and the WAL is checkpointed; a crash in between is repaired on the next
  open (a store opened with the manifest records the missing lines once). A store opened with it
  also erases whatever the manifest lists that the database still holds, and refuses to store a
  listed revision or any event of a listed connection (`permission_denied`, "forgotten source").
- **Losing the key** (the keyring entry is deleted or the machine changes) fails closed. With
  entries in the file and no key in the keyring, opening the manifest raises instead of making a
  new key. If a different key is in the keyring, old lines stay but match nothing: `open_store`
  logs a warning, `pa backup verify` warns (and, being read-only, never writes the keyring or the
  manifest), and `pa backup restore` refuses unless given `--accept-lost-protection`. Accepting
  makes a new key; text erased before then can return from older backups.
- **Restore order and guarantees.** The backup is copied first and the copy is verified and used.
  Under the instance lock the live database is then reconciled into the manifest (without the
  identity check of `open_store`), so an erasure made by a process that had no manifest is
  recorded before the live database is replaced; an unreadable live database stops the restore.
  A manifest that is unreadable, or whose highest sequence (after that reconcile) is below the
  backup's, also stops it before anything is replaced. The live database is checkpointed before
  its `-wal` is removed. Copy the manifest file together with each off-machine backup.
- **Sync.** A listed identity is dropped when a provider page is staged and skipped at
  publication, so one forgotten message neither stays in staging nor blocks the cursor;
  `SyncRepository.suppressed_count(batch_id)` reports the number (in memory, per process).
  Direct `record_source_event` still raises `permission_denied`.
- **Permissions.** On POSIX the backup folder is `0700` and its files `0600`; on Windows the
  data folder's inherited ACL applies.
- **`Outbox.reconcile` during recovery is allowed on purpose.** It only asks the provider whether a
  dispatch that ended `unknown` really happened; it never sends, so no hold needs to gate it.
- Not yet wired: only `pa backup` passes the manifest to `open_store`. The runtime supervisor
  (D3.7) must open its store the same way, and `Store` callers that omit it leave erasure with no
  external record.

## WhatsApp bridge probe (owner steps, D1.4)

What it does: links one spare test number as a WhatsApp linked device (Neonize), listens
read-only and reports facts about the connection. The bridge code sends nothing: no message,
read receipt, presence or typing call. The library underneath does acknowledge delivery to the
server and to senders, so a sender sees "delivered" ticks for messages the test number receives;
no read receipts and no presence are expected (to confirm on the live run, below). The bridge log
stores no message text in this mode, and the library's own logging is held at ERROR so account
identifiers and message traffic do not reach the terminal. This is not the
control channel yet; sending to the control chat is disabled until the owner-channel loop (D3.8).

Needs the optional extra and the spare number's phone in hand:

```powershell
uv sync --locked --extra whatsapp
uv run pa whatsapp pair
```

1. `pa whatsapp pair` draws a QR code in the terminal. On the phone: WhatsApp, Linked devices,
   Link a device, scan it. Use the **spare test number**, never the personal one.
2. It prints `paired` and a hashed account reference (`acct_...`, never a phone number), then
   stays up for `--linger-seconds` (default 60). WhatsApp sends the initial history right after
   linking and never again, so do not interrupt it: the history depth the probe reports comes
   from this moment. `--timeout-seconds` (default 240) bounds the wait for the scan.
3. The session is kept by Neonize in `<data_dir>/whatsapp/session.db`. Nothing else reads it. The
   keyed hash secret is a `whatsapp_id_hash_key` entry for service `personal-assistant-agent` in
   the Credential Manager; delete both the entry and the `whatsapp` folder to unlink locally, and
   remove the linked device on the phone.
4. Run the probe with the phone nearby:

   ```powershell
   uv run pa probe whatsapp --minutes 30
   ```

   During the window: send a few known messages to the test number from another phone (note how
   many), edit and delete one, and toggle the laptop's network off and on once. The probe is
   passive, so a reconnect only shows up if you cause one. It never starts a pairing: without a
   session it says to run `pa whatsapp pair`.

What the report holds (written to `<data_dir>/probes`, outside the repository; an `--out` inside
the working tree is refused): connection, disconnection and reconnect events with times; the
number of chats seen and, for the busiest 50, a keyed short hash and event counts by kind (live
and history); whether a history sync arrived, how many conversations and messages it held and
how far back the oldest message goes; whether the self-chat was seen; the age of the newest live
message; the duplicate-delivery count (the AD-27 fallback evidence: compare the message counts
with what you sent); the bridge epoch. Hashes are keyed HMACs with a secret in the keyring, so
they cannot be turned back into numbers by trying numbers.

Expected failures, typed and without provider text: `source_unavailable` with
`not_paired` (the session needs a QR: run `pa whatsapp pair`), `logged_out` (the device was
removed on the phone), `stream_replaced` (the account was opened elsewhere), or a connect
timeout.

Not yet verified, because it needs the live run: that the session database path works as a
Windows path, the unit of `Info.Timestamp`, and what an edit event holds in `Info.ID`. Also probe
evidence to confirm: the library acknowledges delivery (delivered ticks on the sender's phone)
and sends no read receipt (no blue ticks) and no presence ("online"). This is library behaviour
the code cannot switch off, so check it from the second phone during the probe window. The probe
report records the installed Neonize version. `--timeout-seconds` must be 10 to 600 and
`--linger-seconds` 0 to 600.

## Telegram control channel (owner steps, D3.13)

Telegram (official Bot API) is the control channel; the CLI stays the fallback (AD-27). All names
below are placeholders. Nothing here uses a live account until you run it.

1. In Telegram, ask `@BotFather` for a new bot with `/newbot`. Keep the token to yourself: it
   is a password. Nothing in this repository, `.env` or the database ever holds it.
2. Store the token (hidden input; it is checked with `getMe` and kept in the Windows Credential
   Manager under `telegram_bot_token`; only the bot username is printed):

   ```powershell
   uv run pa telegram import-token
   ```

3. Pair your account. The command prints a one-time code and the bot username. In a **private**
   chat with the bot, send exactly `/pair <code>`. The code has 8 characters, works once, lasts
   5 minutes and allows 5 attempts; every `/pair` message uses an attempt, including one from a
   group, a bot or a forward (those are refused). The binding (your user ID, chat ID and the
   bot's ID) goes to the keyring as `telegram_owner_binding`, and a `telegram` connection is
   registered in the database. `--replace` re-pairs.

   ```powershell
   uv run pa telegram pair --db <db> --owner <owner>
   ```

4. Run the bot until Ctrl-C. This is the interim runner until `pa run` (D3.7) absorbs it. It
   long-polls (25 s), answers commands through the owner-channel loop and the `notify_owner`
   effects path, and keeps the update offset in `<data_dir>\telegram\offset`:

   ```powershell
   uv run pa telegram run --db <db> --owner <owner>
   uv run pa telegram status
   ```

   `status` shows whether a token and a binding exist, the bot username, the last poll time and
   the offset. It shows the user and chat IDs masked to their last three digits.

Facts to know:

- **Not end-to-end encrypted.** Bot chats are cloud chats that Telegram can read. Set
  `PA_TELEGRAM_MINIMAL_REPLIES=true` so `/tasks` and `/why` replies carry IDs, states and dates
  only (no titles, no next actions). Approval requests and reminders are not minimised: they
  carry the preview you need to decide. The default is off.
- **Four Bot API methods only:** `getMe`, `getUpdates`, `sendMessage`, `deleteWebhook`. No
  webhook, no listening port, no inline buttons, no formatting, link previews off. `run` and
  `pair` call `deleteWebhook` once (without dropping pending updates) so `getUpdates` works.
- **Only your account counts.** Messages from any other user, group, bot or channel are dropped
  before their text is read and counted; forwarded, quoted and edited messages are never
  commands (the same router rules as every channel).
- **A reply is sent once.** A timeout after sending is `unknown` and is never resent; a refusal
  by Telegram is `known_not_sent`. The Bot API cannot list what a bot sent, so an unknown
  reply stays unknown.
- **A command that cannot be handled gets no reply.** If handling a message fails with a typed
  error the loop cannot turn into a reply, the run counts it (`errors N` when it stops) and
  goes on; the chat stays silent for that message. Send `/status` to check, or use the CLI.
- **Pairing code safety.** The code is compared before the chat is judged: if the right code
  arrives in a group, from a bot, forwarded, quoted or edited, the code is burned and
  `pa telegram pair` must be run again.
- **Offset per bot.** `<data_dir>\telegram\offset` holds `<bot_id>:<update_id>`; an offset
  left by another bot reads as 0.
- **Revoking.** If the token leaks, revoke it with `@BotFather` (`/revoke`), then run
  `pa telegram import-token` and `pa telegram pair --replace` again.

Bot API fields this slice relies on, checked on 27 October 2026 against core.telegram.org/bots/api
and context7 (`/websites/core_telegram_bots_api`): `getUpdates` `offset`, `timeout`, `limit`,
`allowed_updates`, and that it fails while a webhook is set; `Update` `message` and
`edited_message` (at most one per update); `Message` `message_id`, `date` (Unix time), `chat`
(`id`, `type` of `private`, `group`, `supergroup` or `channel`), `from` (`id`, `is_bot`),
`text`, `forward_origin`, `reply_to_message`, `external_reply`, `quote`, `caption`;
`sendMessage` `chat_id`, `text` (1 to 4096 characters after entity parsing) and
`link_preview_options` (`is_disabled`); `deleteWebhook`. Not found in the fetched pages and
therefore taken from the documented response convention, with defensive parsing: the exact
`sendMessage` return type text, `parameters.retry_after` on a 429, and the legacy `forward_from`
(checked as a flag when present, ignored otherwise). The first live run should confirm these.

## Deleted and revoked messages (D3.12)

When a provider says an object is gone (a WhatsApp revoke, a Gmail message that lost its selected
label) the assistant retracts it. The text and the history stay stored for audit until the owner's
own forget or erase; the assistant just never uses them again.

- **What a delete hides.** Every earlier revision of the object is excluded from search, the
  chunk index, evidence reads, the context builder and triage windows. The rows stay in
  `source_events` and `source_bodies`, and `source_retractions` names which delete hid them.
  A revision that arrives after its delete (a late edit) is stored and hidden at once.
- **What it flags.** An open obligation that cites a hidden revision moves to `waiting_user`
  with the reason `source_retracted` in its history, and its reminders are cancelled. Closed or
  cancelled obligations are left as they are. To see what a delete did, read `retraction_effects`
  (one row per obligation, action or triage job, reason `source_retracted`).
- **What it cancels.** Actions that are `proposed`, `awaiting_approval` or `ready` and derive
  from the deleted text (through a flagged obligation, or by citing it as evidence) become
  `cancelled`. An action that is `dispatching`, `known_not_sent`, `unknown` or `confirmed` is
  never touched: the provider may already have acted, and its outcome belongs to the receipt
  path. If a deleted message already caused a send, look at that action yourself.
- **Who can delete a chat message.** Only its author. A WhatsApp revoke is applied only when its
  sender is the author of the message (for a message you sent yourself, your own account).
  A revoke from anyone else, including a group admin removing someone's message, is kept in
  the history, ignored, and listed as skipped with the reason `delete_not_by_author`; the
  message stays in use. This errs on the safe side: such a message is not hidden. A revoke
  that arrives before its message is applied to the message only if the same person sent
  both. Gmail deletes (a label lost, a message deleted) come from your own mailbox and are
  always applied.
  Handles are compared exactly, so the same person seen once by phone number and once by
  another WhatsApp ID is not recognised as the author (again the safe side).
- **Erased text stays erased.** If you erase a message, a later revision of the same
  provider object (for example a Gmail label lost and regained) is not stored, so the
  erased text cannot come back. After restoring a backup the deletion manifest does not yet
  record erased objects, only what the restored database itself still shows.
- **A delete carries no text.** The store refuses a delete that has a body (and a sync batch sets
  such an item aside as a bad item), so a delete can never bring text back.
- **Unchanged text is not read again.** A new revision whose text and flags equal a live
  earlier revision of the same object (a second selected label, a rebuild after a re-add)
  is recorded as skipped with the reason `unchanged_content` and is not sent to the model.
- **Gmail labels.** A message that loses a selected label is a delete; if it regains the label
  it is staged again under a new revision (`readded:` plus its history ID), which replaces
  the delete as the current revision. It is searchable and triaged again; the revision from
  before the loss stays hidden. A deleted chat message is never restored by a later message
  or edit.
- **A delete that cannot be applied stops the sync.** If applying a delete fails with an
  invalid-input error, the publication is rolled back and retried instead of setting the
  delete aside as a bad item, so deleted text is never left retrievable with the cursor
  moved past it. The sync shows as failing until the cause is fixed.
- **It is atomic and repeatable.** The head of the object, the hidden revisions, the flagged
  obligations and the cancelled actions commit with the delete event or not at all. The same
  delete again, or a second delete of the same object, changes nothing.
- **Current revision.** `source_heads` names each object's current revision. A provider time
  orders revisions when both have one; otherwise intake order applies, and a delete is final
  (a later edit does not undo it). For a source that cannot prove order (`unordered`) the later
  intake wins.
- **Event flags.** `from_me`, `forwarded` and `quoted_message_id` are columns written from the
  bridge's own fields. A message that starts with `[wa from_me=yes ...]` is only text. Events
  stored before this change keep their flags (the migration copies them from the old header
  line, marks them `legacy_header` and leaves the body untouched).
- **Routing.** Only messages, edits and emails that are not hidden reach the model. Deletes and
  calendar changes never do. A calendar change has no projection yet, so it is recorded in
  `event_routes` as `calendar` with the reason `no_calendar_projection`.
- **After upgrading a database that already held deletes.** The migration hides the older
  revisions but cannot flag obligations or cancel actions. `reapply_retractions` does that and
  is safe to repeat. Nothing calls it yet: the `pa run` supervisor is to call it at startup
  and `pa doctor` as a one-off.
- **A rebuild after a lost label.** A rebuild lists a message with its current labels as
  revision 1, which equals the stored original, so a message hidden by a label loss stays
  hidden until its label is next added again. This errs on the safe side.

## Poison quarantine and sync state (D3.9; AD-27 items 1 and 3)

- **One bad item no longer stalls a source.** If a revision cannot be stored because the store
  refuses it as `invalid_input` (the usual case: a revision that is already stored with other
  content), it is set aside as a quarantine row, the other events of the batch publish and the
  cursor advances. Any other error during publication still rolls the whole batch back.
- **What a quarantine row holds.** Provider ID, revision, reason (`conflicting_content`,
  `invalid_item`, `over_size`), error category, content hash when known, first and last seen,
  times seen. Never a body, subject, sender or error text. The same revision delivered again
  updates `times seen`. A later healthy revision of the same provider object sets `released_at`
  and the gap closes.
- **See it.** `/status` appends `N quarantined, oldest gap <age>` to a source that has open
  quarantined items, and `sync failing (<category> xN)` to a source whose last runs failed. A
  clean source shows nothing extra. The text carries counts and ages only, no identifiers.
- **A gap closes only when it is healed, and reopens if the item comes back.** A later healthy
  revision published by a later batch releases the gap. Seeing the refused revision again
  reopens it. A healthy revision in the same batch as the refused one releases nothing.
- **Too many refused items stop the publication.** More than 50 quarantined in one publication,
  or at least 5 and over a quarter of its events, is treated as a provider or adapter fault: the
  batch is not published, the cursor stays, and `/status` shows `sync failing (invalid_input xN)`.
  The batch is retried with backoff and fails the same way until the cause is fixed.
- **Forget and erase.** Forgetting a connection deletes its quarantine and sync-state rows.
  Erasing an event deletes the quarantine row for the same revision, and any row of the same
  provider object with the same content hash.
- **Retry timing.** `source_sync_state` holds the last attempt and success, the last failure
  category, consecutive failures and `next_due_at`: 60 s doubling to a 1 h cap, each delay
  shortened by a random factor of 0.75 to 1. A success clears the failures. A run that loses a
  race to another run records the attempt only. The `pa run` supervisor (D3.7) will read
  `next_due_at`; nothing reads it yet.
- **An over-cap rebuild** (more than 10,000 items or 100 MiB staged) fails with
  `budget_exhausted`, the cursor stays `rebuild_required` and nothing is truncated. Narrowing
  the scope is an explicit configuration change.

## `pa run`: the runtime supervisor (D3.7, fixture mode)

`pa run` is the one long-running process. It holds the instance lock for its database, so a second
`pa run`, `pa backup restore` or `pa sync --now` is refused while it runs ("pa run is active; it
will sync on its own" for the last). It reads its owner from `PA_RUN_OWNER` (or `--owner`) and its
database from `PA_DATA_DIR` and `PA_MODE` (or `--db`); `PA_RUN_*` settings tune the intervals.

Start-up order: settings; in personal mode a `--db` outside the data directory is refused (the
storage gate and the manifest key belong to that directory), then personal mode is refused unless
`pa doctor`'s storage checks pass (both before anything is touched; fixture mode leaves `--db`
free); the instance lock; the store opened with the deletion manifest;
`synchronise_on_open` (the manifest is applied before the identity check and before any loop);
`verify_identity` (a restored or copied database enters recovery: sync keeps running, notices
pause); stranded specialist claims retired and in-flight dispatches made `unknown`.

What runs:

- **Sync, one task per active connection**, scheduled from `source_sync_state.next_due_at`. After a
  run that published, the next one waits the provider's base interval (Gmail 5 min, Calendar
  10 min, WhatsApp 1 min, others 5 min). A run that published nothing and left no batch staging (an
  expired cursor, an empty page) also waits the base interval, so it cannot hot-loop. A batch left
  staging resumes after `PA_RUN_RETRY_DELAY_S` (5 s, at most 50 slices in a row). Five lost races
  (`stale_revision`) in a row are recorded as a failure, so the stored exponential backoff applies.
  The connection and its state are re-read before every run; a paused, revoked or forgotten
  connection stops its task, and a re-activated one is picked up within 30 s. A failed run waits
  at least the retry delay even when its failure could not be recorded, so a store fault cannot
  turn a provider outage into a hot loop. A (re)started task waits a seeded random
  0 to `PA_RUN_START_JITTER_S` (10 s) and never runs before its persisted last attempt plus the
  base interval (or plus the retry delay when a batch was left staging), so a restart loop does
  not call a provider each time; at most `PA_RUN_SYNC_CONCURRENCY` (2) slices run at once. The
  Telegram control connection is never a sync source, so owner commands cannot become source
  events. Health lines name a source `provider:<ordinal>`, never its connection ID (the Telegram
  one carries the bot ID).
- **Triage**, one job at a time, sleeping when none is due.
- **Reminders and notices** every 30 s through the Outbox; an `unknown` action is never sent again
  and is only reconciled from exactly one matching provider record, asked again with a doubling
  delay.
- **Owner channel**: the Telegram poller in a worker thread (poll length `PA_RUN_TELEGRAM_POLL_TIMEOUT_S`,
  5 s). Any failure restarts it with backoff; a 409 (another poller or a webhook) is shown; a
  rejected token stops only the poller.
- **Backups** every `PA_RUN_BACKUP_INTERVAL_H` (24), keeping `PA_RUN_BACKUP_KEEP` (7), scheduled from
  the newest backup's timestamp so a restart does not repeat one. A failure is shown and retried
  an hour later; it never stops anything.
- **Receipt prune** once per `PA_RUN_PRUNE_INTERVAL_H` (24).

Health is content-free (a category or an exception class name, never a message). The supervisor
keeps it in `RuntimeHealth.status_lines()` and in `<database>.run-status.json` beside the
database (state `running` or `stopped`, plus the lines). `/status` shows them (D3.14): see
[`/status` runtime line](#onboarding-real-sources-and-status-health-d314-part-a).

Shutdown (Ctrl-C, SIGTERM or SIGBREAK): new work stops, work in flight gets `PA_RUN_SHUTDOWN_GRACE_S`
(10 s), the rest is cancelled, then the store closes and the lock is released. Cancellation lands
at an `await`, never inside a write transaction, so a cancelled sync slice publishes nothing and
the next run resumes its staged batch. Blocking calls (Telegram HTTP, a backup, a notice send) run
in worker threads and cannot be interrupted: a stop waits for the one in flight.

If building the owner channel fails at start (a paused pairing, a keyring error), `pa run` goes on
without it and shows `owner_channel: failing (<category>)`.

`pa sync --now <connection>` runs one foreground pass and needs the same adapter.

### Not built yet, and known limits (owner steps or later slices)

- **Real provider adapters** are registered by D3.14 (below): Gmail and Calendar from the
  keyring, WhatsApp from a bridge and a chat selection. A connection whose adapter is not ready is
  shown as `not ready`. The WhatsApp bridge that exists records no message text, so that slot stays
  not ready in production (see "WhatsApp" below).
- **Restart behaviour.** A restart runs nothing before the persisted last attempt plus the
  interval, and resumes a staged batch after the retry delay. There is no catch-up of a missed
  schedule beyond that. `reapply_retractions` at start-up is part B of D3.14.
- **A stale run-status file after a crash** keeps `state: running`; `/status` and `pa status`
  believe it only while the instance lock is held (D3.14).
- **Other writers that bypass the lock:** `pa telegram run`, the owner CLI verbs (`pa inbox`,
  `pa approve`, ...) and `pa backup create` open the database without the instance lock. Do not
  run them against a database `pa run` has open until they take it too.
- **The wrong-account check** at `pa connect` is in (D3.14, `check_principal`); the check inside
  consent and inside `set_connection_state` is D2.9's.
- **A Windows service or autostart** and a first real run on the owner's machine (owner steps).
- **Deferred from the re-review:**
  - A provider-name denylist cannot separate roles. A future WhatsApp control chat needs a role
    marker on the connection, not a provider name (today only `telegram`, matched after
    `strip().casefold()`, is kept out of sync, also by `pa sync --now`).
  - A hung provider call holds a sync concurrency slot, so adapters must carry their own timeouts.
  - Between the data-directory check and the open, a junction swap could redirect the path; this
    needs local write access to the data directory.
  - An embedded NUL in `--db` raises a traceback (it fails closed).
  - A damaged `last_attempt_at` is tolerated (clamped to one interval, an unreadable row is
    treated as absent); a far-future stored `next_due_at` (backoff) is still honoured as written.

## Onboarding, real sources and `/status` health (D3.14 part A)

A fresh machine, in this order (the full guide with every step is [`setup.md`](setup.md)):

```powershell
uv run pa setup --owner <owner>                  # data folder, database, manifest, identity, owner
uv run pa google import-client <client_secret.json>; uv run pa google consent
uv run pa telegram import-token; uv run pa telegram pair --db <pa.db> --owner <owner>
uv run pa connect gmail; uv run pa connect google_calendar; uv run pa connect telegram
uv run pa run --owner <owner>
```

- **`pa setup --owner <id>`** makes the private data folder, then opens the store through the same
  start-up path as `pa run` (storage checks first in personal mode, the instance lock, the deletion
  manifest and its key, `synchronise_on_open`, the instance identity) and creates the owner and the
  owner entity (a `person` entity named "Owner"). Idempotent. Refuses a data folder or database
  inside the repository, and a personal-mode machine whose storage checks fail, before anything
  but the empty private folder exists. Refused while `pa run` runs.
- **`pa connect <provider>`** also takes the instance lock. Gmail and Calendar need consent
  (`google_client_id`, `google_client_secret`, `google_refresh_token`, `google_granted_scopes` in
  the keyring) and ask Google which account the credential belongs to (`users.getProfile`, the
  primary calendar's own ID); that account is the connection's `provider_principal`. A second,
  different account while another is connected is refused (`permission_denied`, no address in the
  text), and so is an account other than the one a consent recorded (`google_principal`, written by
  D2.9's consent when it lands). A forgotten connection is history: connecting again makes a new
  connection with its own ID. WhatsApp: `--list` shows the hashed chats the bridge log saw,
  `--chat <ref>` selects them (stored as hashed references in `whatsapp\selected-chats.json`) and
  the account principal is the sender reference of the owner's own messages in the log (none or
  several: refused). Telegram: confirms `pa telegram pair` registered the control connection, and
  registers it if the keyring has a pairing but this database has no row.
- **The owner alias.** `FactPublishingLinker` publishes a temporal fact only for an alias that is
  confirmed, and `IdentityService.confirm_alias` needs evidence: a retained event authored by the
  handle on that connection. A new connection has none, so the alias is `pending` until such an
  event exists; `pa connect` re-run, or `ProductionLinker` at the moment it publishes, then
  confirms it from the first such event. The handle is derived, never typed: the Gmail address
  (lower case, an author only on a message Gmail labels SENT) or the WhatsApp sender reference.
  Calendar events and the Telegram control channel carry no author, so they have no alias. With
  Gmail synced on INBOX only, the first owner-authored message is a mail the owner sends to
  themselves (it carries INBOX and SENT).
- **Production linker.** `pa run` triages with `ProductionLinker`: one `FactPublishingLinker` per
  handle, chosen by the connection a window came from; a connection with no handle links without
  facts. The alias is confirmed under an owner-channel context issued by the wiring; a failure to
  confirm leaves the fact unpublished and never blocks the obligation.
- **Registry.** Gmail and Calendar factories wait for the keyring (`requires_secrets`) and build
  `GmailAdapter` and `CalendarAdapter` from lazily created, loop-owned HTTP clients; building makes
  no call. The Telegram connection has no slot and the supervisor never syncs it.
- **WhatsApp: where the bridge runs.** Decision: a task inside `pa run`, not a second
  `pa whatsapp run` process. One process holds the instance lock, the Neonize session file and the
  log writer, a stop is one graceful shutdown, `NeonizeBridge.read` reads in-process connection
  state that a second process could not share, and there is nothing for the owner to remember to
  start. **Not implemented yet:** the bridge supplier of production returns none, because the
  bridge log has no text column and `BridgeMode.LIVE` is refused (a text-carrying mode stores
  message text on disk and needs its own decision). The factory, the selection and the adapter are
  built and tested against the fake bridge; the slot reports `not ready`.
- **`/status` runtime line.** The reply has a `Runtime:` line after the header. It reads
  `<database>.run-status.json` and probes the instance lock: `Runtime: running` (with `, N
  failing` and up to two `! <component>: ...` health lines, the rest counted) while the lock is held,
  otherwise `Runtime: not running (stale: last recorded <state> at <time>)` or `(no run recorded)`;
  a stale file's lines are never shown. Lines are cleaned and clipped; the reply stays within 12
  lines (connections give up room first).
- **Per-message prune removed.** `OwnerChannelLoop.process` no longer deletes receipts; the
  supervisor's periodic `prune_receipts` is the only prune (its stat still counts what it removes).
- **Wiring for D2.9.** When D2.9 lands: `pa google consent` passes `expected_principal` from the
  owner's connections (`run_consent`) and the keyring then holds `google_principal`; `connect`
  already compares against it. Replace `check_principal` with
  `google_auth.check_reconsent_principal`, pass `verified_principal` to
  `set_connection_state` wherever a connection is resumed, and swap the local connection reader
  for the repository's `list_connections`.

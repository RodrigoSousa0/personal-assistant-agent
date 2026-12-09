# Operations

<!-- developer:start -->
**Who reads what.** The owner sections of this guide use `john` and nothing else: Start-up order, Effects
and owner decisions, Erasure and forget, Backup and restore, the Telegram control channel, Onboarding,
Guided setup, The John AI command line, Windows autostart, and Installing and updating John AI. Every
other section is a developer note about how a slice was built and verified; it may use `uv run` and the
hidden `pa` alias of `john`. A test (`tests/unit/test_owner_text.py`) fails when an owner section says
`uv` or `pa <verb>`.
<!-- developer:end -->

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

`john fixture g1` and `john fixture g2` call step 3 on a fresh database to show the order. No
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

## Retention and erasure (D3.21, AD-31)

Two different acts, tested separately and in both orders (`tests/integration/test_body_retention.py`).

- **Retention** (`pa.db.retention.drop_processed_bodies`, the supervisor's `retention` task) drops
  only the *text*. A message is *processed* when its triage window finished (or failed for good),
  its chat window was digested (`pa.ingest.digest`, WhatsApp only; a window the model cannot read
  ends after 3 failed runs) and it was chunked. Then, once `PA_CHAT_BODY_DAYS` (WhatsApp, default 7;
  0 means as soon as processed) or `PA_MAIL_BODY_DAYS` (Gmail, default 90) passed since the text was
  stored, the body row goes. For WhatsApp the raw-text chunks (their full-text rows and vectors) go
  with it. The event row stays `retained` with its IDs, hashes, sender and time. Everything derived
  stays: obligations, facts, the chat digest, memory notes. `/why` and `john why` say "message text
  no longer kept" with the time and sender. The calendar's event text is never dropped. A crash
  between processing and deletion needs no repair: the next pass finds the same rows.
- **Excluding a chat** (`john sources exclude`; review B, M4) also ends the stored text of that chat.
  The digest never runs for an excluded chat, so waiting for it would keep its bodies and chunks for
  ever and leave them searchable. The supervisor passes the exclusion list to retention on every
  pass, and the text of an excluded chat is then due at once: no grace period, no triage or digest
  wait; its bodies, raw-text chunks (full-text rows, vectors) and staged copies go at the next pass
  (within a minute while `john run` is up). The derived items stay (obligations, facts, digest
  lines already written); removing those is `--forget`. Including the chat again does not bring the
  text back. Tested in `tests/integration/test_excluded_chat_retention.py`.
- **Erasure** (`erase_event_body`, `erase_chat`, forgetting a source, `john sources exclude --forget`)
  removes the text *and* what was derived from it, by the triggers above. It does the same whether or
  not retention already dropped the text. A digest line two chats both state rests on both, so
  erasing either chat removes it.
- **Chat names and the owner's own identity (D3.x).** While the bridge runs it keeps the display
  name of each chat (a group subject, a contact's saved or push name) in
  `<data_dir>/whatsapp/chat-names.json`, keyed by the hashed chat reference, so the picker in
  `john onboard whatsapp`, `john sources` and `john connect whatsapp --list` can show a name next to
  the short reference ("(no name yet)" when none is known). Only chats the bridge log already has
  are named; the address book is not copied. The file is personal data: created owner-only (mode
  0600 on POSIX; on Windows the user-private `%LOCALAPPDATA%` folder ACL is the protection), written
  atomically, names stripped of control and bidi characters and capped at 60 characters. A name is
  kept while its chat had message activity within `PA_CHAT_BODY_DAYS` (at least one day), is pruned
  on read as well as on write, and a refresh from the contact list never renews it. It is never put
  in the database, a log line, the model context, a digest, a snapshot or a Telegram message.
  Names can imitate each other, so the picker says the short reference is the one that identifies a
  chat. Erasure: disconnecting WhatsApp (`/sources disconnect whatsapp`, `john sources disconnect
  whatsapp`) deletes the names file and `own-identity.json` and leaves an erased marker
  (`chat-names.erased`) that a bridge still running honours at its next flush (it writes nothing and
  drops its names); `john sources exclude <chat> --forget` drops that chat's name and the running
  bridge notices. Connecting again lifts the marker. `whatsapp/own-identity.json` holds the two
  hashed sender references (phone number and LID) of the linked account, which is how
  `john connect whatsapp` tells the owner's own messages from another account's. A computer linked
  by an older version reconnects once during `john onboard whatsapp`: no QR code (a lost link stops
  with a pointer to `john whatsapp pair`), no log row written, and refused while `john run` holds
  the instance.
- The digest lines are owner notes of kind `info`, source `chat_digest` (migration 030). They are
  untrusted: other people's words shaped them. `pa.memory.digest.digest_items` reads them typed.
- **Privacy note.** All chat text sits on disk for up to the grace period (and in the bridge log
  only until the sync cursor passed it). The data folder is protected by the OS account; WAL is not
  encryption. At grace 0 a preparation that has not run yet loses its source text: keep the default
  unless you know the next step was prepared.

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

### What John AI remembers: `john memory` and `/memory` (D11.12)

- `john memory` (and `/memory` in Telegram or the session) lists every saved note and profile line,
  each with a short ID (the first 8 characters after `note_`), where it came from (`pinned`, or
  `from your message <date>` and `evictable`), and each list's use of its cap
  (`[42% - 924/2,200 chars]`). Notes that do not fit in the context pack are listed too.
  `john memory forget|pin|unpin <id>` and `/memory forget|pin|unpin <id>` change one. The same
  short ID works in chat ("forget 3fa2c1d0"). A forget is written to the deletion manifest, so a
  restored backup does not bring the note back; where the manifest cannot be opened the forget is
  refused rather than done without that record.
- The listing is said by the voice (`PA_VOICE=model`), in pieces. Every entry's ID and each
  usage figure are checked as exact pieces: a draft that drops or invents an entry is refused,
  and after the last try the listing goes out as code wrote it (counted as a voice fallback).
  With `PA_VOICE=off` or no real model, the code listing is shown. `--counts`, `history`, the
  export and the one-line result of forget, pin and unpin are always code-written.
- In a minimal-reply Telegram chat `/memory` answers with a pointer to `john memory`; the notes are
  never put in that chat. Telegram messages are plain text with no entities taken from note text.
- `john memory export --out <file.md>` writes a Markdown copy, from the terminal only. Every entry
  is escaped (no heading, list, link, code or HTML can come from a note), chat-digest lines sit
  under `## Read from your chats (never imported)`, and the file is refused inside a git working
  tree or over an existing file. **An export is a personal copy outside erasure**: forgetting or
  erasing something in John AI does not change a file you already exported. Keep it private and
  delete it yourself.

### One-time VACUUM after upgrading an older database

`secure_delete` only scrubs pages freed **after** it was switched on (migration 010). A database
created before schema 10 can still hold erased text in pages freed earlier. After upgrading such a
database, run once, with no other process using it:

```powershell
& "$env:LOCALAPPDATA\JohnAI\venv\Scripts\python.exe" -c "import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); c.execute('VACUUM'); c.close()" <path-to-db>
```

Fixture databases can simply be recreated. Take a verified backup first for any database you
intend to keep; never restore a backup that predates an erasure (plan 24.7).

## Personal procedures (skills)

- No `skill_learning_policy` row means learning is off. `development` mode allows learning,
  validation and activation; `frozen` (promotion, pilot, final runs) denies every catalog write;
  `paused` stores lessons but neither reviews nor activates. `disable` is allowed from an owner
  channel in `paused` or missing policy.
- Action-bearing procedures are activated only by the owner's own consent from an owner
  channel. Since D4.17c nothing mints that consent (`/skills enable` and `disable`, the matching
  `john skills` verbs and the onboarding step are gone; the chat agent's skills are text-only
  notes), so an
  effect skill cannot be switched on at all until an owner surface for it returns; a learned or
  imported procedure still fails closed.
- Episodes pin exact versions; an activation affects later episodes only. Known limitation: an
  episode that pinned nothing is remembered only in process memory (a schema follow-up).
- `LearningService.reconcile_feedback(ctx)` records lessons a crashed feedback hook missed.

## What is not operational yet

(Partly superseded by the `john run` and D3.14 sections below.) No live source adapter (WhatsApp,
Gmail, Calendar, Leho, bank), no real owner-channel transport,
no scheduler process, no backup/restore drill, no recovery generation (H-10), no personal-mode
admission on any machine. See the handoff table in `docs/delivery/status.md`.

## Google read-only probe (owner steps, D1.4)

`john probe gmail` and `john probe calendar` read your own mailbox and calendar once, count and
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
   uv run john google import-client <path-to-client_secret.json>
   ```

   Delete the downloaded file afterwards.
6. Consent in your browser. The command opens Google's consent page, listens once on
   `127.0.0.1` on a random port, and stores the refresh token in the Credential Manager. It
   prints the granted scopes and the first access-token expiry, never a token:

   ```powershell
   uv run john google consent
   ```

   It refuses, and stores nothing, if Google grants anything other than exactly the two read
   scopes (for example because you unticked one on the consent screen, or a write scope appears).
   If that happens, remove the app's access at your Google account's third-party access page and
   consent again.
7. Run the probes (no Ollama or GPU involved):

   ```powershell
   uv run john probe gmail
   uv run john probe calendar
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
expired or revoked; run john google consent" (also what a Testing-status project causes after about
seven days, because Google then expires the refresh token); `rate_limited`; `source_unavailable`.
Nothing retries on its own. To revoke access, remove the app in your Google account and delete the
four `google_*` entries for service `personal-assistant-agent` in the Credential Manager.

## Backup, restore and the deletion manifest (D2.4, D11.1; AD-27 item 8)

```powershell
john backup create --db <pa.db> [--dest <folder>] [--keep 7]
john backup verify <backup>.db
john backup restore <backup>.db --db <pa.db>
```

- **Create** takes a consistent snapshot with SQLite's online backup API (the running writer is
  never blocked) into `<data_dir>\backups` by default, as `<stamp>.db` plus `<stamp>.manifest.json`
  (schema version, instance ID, SHA-256, `created_at`, the deletion manifest's highest sequence
  and the per-connection cursor versions; IDs and hashes only). A folder inside any repository
  working tree is refused. Only the newest 7 are kept, because every older backup still holds text
  the owner may since have erased. There is no encryption beyond the encrypted volume. While
  `john run` runs, its supervisor also takes a backup into `<data_dir>\backups` on a schedule
  (every `PA_RUN_BACKUP_INTERVAL_H` hours, default 24, keeping `PA_RUN_BACKUP_KEEP`, default 7; a
  failed one is shown and tried again an hour later; see "Backups" under `john run`), so `create`
  by hand is for an extra copy, such as before a restore.
- **Verify** checks the hash, opens the copy read-only, runs `integrity_check` and refuses a schema
  newer than the code. It prints warnings (exit code still 0) when the deletion manifest's key was
  replaced or the manifest is behind the backup.
- **Restore** is refused while another process holds `<pa.db>.instance.lock` (the future `john run`
  must hold that same lock for its whole life). It builds the restored copy next to the live
  database: new instance ID, deletion manifest reapplied, recovery entered with reason `restore`
  (restored approvals expire, holds apply, notices pause). Only then are the identity file and the
  database renamed into place. Review with `john recovery status`; release holds one obligation or
  connection at a time. The live database it replaces is not kept: it is not a backup.
- **Deletion manifest.** `<data_dir>\deletion-manifest.jsonl` is append-only JSON lines: a sequence,
  a kind (`event_erased`, `connection_forgotten`, or `key` for a key epoch), an HMAC-SHA256 of the
  identity and a time. No plaintext identifier is written. The HMAC key is random per install and
  lives in the Credential Manager (`deletion_manifest_key`). For an erased event an entry is
  appended after the database erase commits and the WAL is checkpointed; a crash in between is
  repaired on the next open (a store opened with the manifest records the missing lines once).
  Forgetting a note or removing a chat skill (D4.19e) is the other way round: the lines are
  written to the manifest **before** the database change, because a note's lines need its text,
  which the change scrubs. A busy lock (`source_unavailable`) or a manifest that cannot be
  trusted (`verifier_failed`) therefore refuses the forget with nothing changed, and the owner
  retries. A failure after the append leaves a listed note that still exists; the next open or
  restore removes it, and a retry records nothing twice. A note edited while the lines were being
  written is refused with `stale_revision` and nothing changes (retry). A store opened with it
  also erases whatever the manifest lists that the database still holds, and refuses to store a
  listed revision or any event of a listed connection (`permission_denied`, "forgotten source").
- **A manifest that "cannot be trusted"** (`verifier_failed`: a line does not parse, the chain,
  head or keyring mark disagree) stops every append, restore and open that needs it; nothing is
  treated as empty and nothing is repaired in place. What the code supports: `john backup verify`
  on the last backup and `john backup restore` of that backup together with the manifest file
  (and its `.head`) copied off-machine with it. For a lost or replaced key see the next item. The
  code has no command that rewrites or truncates a damaged manifest.
- **Losing the key** (the keyring entry is deleted or the machine changes) fails closed. With
  entries in the file and no key in the keyring, opening the manifest raises instead of making a
  new key. If a different key is in the keyring, old lines stay but match nothing: `open_store`
  logs a warning, `john backup verify` warns (and, being read-only, never writes the keyring or the
  manifest), and `john backup restore` refuses unless given `--accept-lost-protection`. Accepting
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
- **Who opens the store with the manifest.** `john backup` and the runtime supervisor (`john run`,
  `pa.ops.runtime`) both open the store with the deletion manifest; a `Store` caller that omits it
  leaves erasure with no external record.
- **An upgrade of the schema is one-way.** The first start of a newer version applies its
  migrations, and an older version then refuses the database ("schema version is newer than
  this code supports"). Migration 035, the first after v1.0.0, adds indexes only (no table,
  column or row changes), and going back to v1.0.0 still needs a backup taken before it. Run
  `john backup create` before the first start of a version with a new migration, and restore
  that backup with the older version if you return to it.

## WhatsApp bridge probe (owner steps, D1.4)

What it does: links one spare test number as a WhatsApp linked device (Neonize), listens
read-only and reports facts about the connection. The bridge code sends nothing: no message,
read receipt, presence or typing call. The library underneath does acknowledge delivery to the
server and to senders, so a sender sees "delivered" ticks for messages the test number receives;
no read receipts and no presence are expected (to confirm on the live run, below). The bridge log
stores no message text in this mode (`john run` and `john whatsapp pair` use text mode, D3.21: see
"Retention and erasure"), and the library's own logging is held at ERROR so account
identifiers and message traffic do not reach the terminal. This is not the
control channel yet; sending to the control chat is disabled until the owner-channel loop (D3.8).

Needs the optional extra and the spare number's phone in hand:

```powershell
uv sync --locked --extra whatsapp
uv run john whatsapp pair
```

1. `john whatsapp pair` draws a QR code in the terminal. On the phone: WhatsApp, Linked devices,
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
   uv run john probe whatsapp --minutes 30
   ```

   During the window: send a few known messages to the test number from another phone (note how
   many), edit and delete one, and toggle the laptop's network off and on once. The probe is
   passive, so a reconnect only shows up if you cause one. It never starts a pairing: without a
   session it says to run `john whatsapp pair`.

What the report holds (written to `<data_dir>/probes`, outside the repository; an `--out` inside
the working tree is refused): connection, disconnection and reconnect events with times; the
number of chats seen and, for the busiest 50, a keyed short hash and event counts by kind (live
and history); whether a history sync arrived, how many conversations and messages it held and
how far back the oldest message goes; whether the self-chat was seen; the age of the newest live
message; the duplicate-delivery count (the AD-27 fallback evidence: compare the message counts
with what you sent); the bridge epoch. Hashes are keyed HMACs with a secret in the keyring, so
they cannot be turned back into numbers by trying numbers.

Expected failures, typed and without provider text: `source_unavailable` with
`not_paired` (the session needs a QR: run `john whatsapp pair`), `logged_out` (the device was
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
   john telegram import-token
   ```

3. Pair your account. The command prints a one-time code and the bot username. In a **private**
   chat with the bot, send exactly `/pair <code>`. The code has 8 characters, works once, lasts
   5 minutes and allows 5 attempts; every `/pair` message uses an attempt, including one from a
   group, a bot or a forward (those are refused). The binding (your user ID, chat ID and the
   bot's ID) goes to the keyring as `telegram_owner_binding`, and a `telegram` connection is
   registered in the database. `--replace` re-pairs.

   ```powershell
   john telegram pair --db <db> --owner <owner>
   ```

4. Run the bot until Ctrl-C. This is the interim runner until `john run` (D3.7) absorbs it. It
   long-polls (25 s), answers commands through the owner-channel loop and the `notify_owner`
   effects path, and keeps the update offset in `<data_dir>\telegram\offset`:

   ```powershell
   john telegram run --db <db> --owner <owner>
   john telegram status
   ```

   `status` shows whether a token and a binding exist, the bot username, the last poll time and
   the offset. It shows the user and chat IDs masked to their last three digits.

Facts to know:

- **Not end-to-end encrypted.** Bot chats are cloud chats that Telegram can read. Set
  `PA_TELEGRAM_MINIMAL_REPLIES=true` so `/tasks` and `/why` replies carry IDs, states and dates
  only (no titles, no next actions). Approval requests and reminders are not minimised: they
  carry the preview you need to decide. The default is off.
- **Eight Bot API methods only:** `getMe`, `getUpdates`, `sendMessage`, `sendChatAction`,
  `deleteWebhook`, `setMyCommands`, `answerCallbackQuery`, `editMessageReplyMarkup`. No webhook,
  no listening port of its own (the app below listens on loopback), no formatting, link previews
  off. Inline buttons exist only on notices that
  code builds (see "Telegram buttons, taps and swipe-replies (D4.17a)" below). `run` and `pair`
  call `deleteWebhook` once (without dropping pending updates) so `getUpdates` works.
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
  `john telegram pair` must be run again.
- **Offset per bot.** `<data_dir>\telegram\offset` holds `<bot_id>:<update_id>`; an offset
  left by another bot reads as 0.
- **Revoking.** If the token leaks, revoke it with `@BotFather` (`/revoke`), then run
  `john telegram import-token` and `john telegram pair --replace` again.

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
  calendar changes never do. A calendar change is projected (see "Calendar projection") and
  recorded in `event_routes` as `calendar` with the outcome as the reason.
- **After upgrading a database that already held deletes.** The migration hides the older
  revisions but cannot flag obligations or cancel actions. `reapply_retractions` does that and
  is safe to repeat. Nothing calls it yet: the `john run` supervisor is to call it at startup
  and `john doctor` as a one-off.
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
- **What an adapter sets aside (D3.20b).** An item the adapter cannot turn into an event no longer
  ends the batch (which made the next run meet it again, until it left the window). Gmail: a
  message over 500 MIME parts or 20 levels, a date or zone out of range, or an answer for another
  ID. WhatsApp: an event with a bad kind, time, zone, flag or ID (an unusable message ID is named
  by its log sequence). Calendar: an unknown status, a recurring exception without
  `originalStartTime`, or an event the client cannot parse (it must still carry an ID and an
  ETag). All become `invalid_item` rows; the rest of the page publishes. An item whose own ID is
  unusable as an ID (a Gmail listing ID, a Calendar ID outside letters, digits, `_` and `-`)
  cannot name a row and still fails the page.
- **Two kinds of row that are not poison (D3.20b).** `/status` and `john status` count them
  apart from "quarantined" / "unreadable items". A *rebuild-cap gap* is the `over_size` row whose
  provider ID starts with `coverage:` and reads "older mail not ingested (rebuild cap reached)".
  An *unapplied delete* is a row whose revision starts with `delete-rejected:`: a Calendar
  cancelled event or a WhatsApp revoke the adapter could not read. The delete did not happen, so
  what it would have removed may still be in use; it reads "N delete(s) could not be applied" and
  is the first thing the source line shows. Both prefixes are built by code from identifiers
  only (`COVERAGE_GAP_PREFIX`, `DELETE_REJECT_PREFIX` in `db/sync.py`); no new reason and no
  migration was needed.
- **A rebuild that meets the batch cap (D3.20b).** Gmail stops fetching at 10,000 messages or the
  byte cap, publishes what fits with the history anchor as the cursor, and records one
  `over_size` row (`coverage:rebuild-cap`) so the gap shows in `/status`; the next run is an
  incremental replay, not a second full fetch. A page that is already full of rejected items
  keeps the gap row and drops the overflow from the end.
- **Calendar `timeMin`: what the 90-day bound does and does not cover (D3.20b).** A rebuild lists
  events that end after the batch's start minus 90 days, with recurring series expanded
  (`singleEvents=true`). It is therefore not a complete history: an event, or an occurrence of a
  series, that ended earlier is not ingested, and nothing records that it was left out (unlike
  Gmail, there is no gap row). Later changes arrive through the sync token the bounded listing
  issues, and the request that uses it carries no bound. Not verified against Google: whether a
  change to an event outside the original window is delivered by that token. The bound comes from
  the batch (`created_at`), so every page of a listing repeats it; an upgrade does not rebuild an
  existing cursor, and a batch that was staging across the upgrade may meet one `400` on its
  page token and recover through the 24-hour age-out below. No `timeMax` is sent, so how far an
  endless series is expanded forward is still Google's choice (see "Recurring series").
- **A refused request is not a revoked sign-in (D3.20b).** Only `invalid_grant`, "no Google
  consent is stored" and a credential that belongs to another account end a staged batch as
  revoked. A Google read that gets a 401 refreshes the token and asks once more (writes are never
  repeated); a 401 that survives, or a 403 that is not about quota, is still `permission_denied`
  but keeps the staged pages, so a rebuild resumes. 403 `quotaExceeded`, `dailyLimitExceeded`
  and `backendError` are `rate_limited`. A burst of reads that meet one stale token refreshes it
  once (single flight); a late 401 for a token that was already replaced does not drop the new
  one. `channel/consent_notice.py` sends, for each Google source whose last failure has been
  `permission_denied` for two runs, one fixed notice that names the source (Gmail or Google
  Calendar), says Google refused the sign-in or the access and gives `john onboard google`. It does
  not say the sign-in expired: a 403 can also be "API not enabled" or "calendar no longer
  shared". The episode is that connection's own: its id and the time of its last publication, so a
  healthy Gmail cannot reset a failing Calendar and a second notice needs that source to publish
  again first. The supervisor's outbox pass must call `deliver_consent_notice` (not wired yet).
- **How long staged text lives after a refused request (D3.20b).** A kept batch keeps its staged
  pages (event text) in `sync_staged_events`. The bound is the existing one: `recover` runs at the
  start of every run and ends any open batch with no progress for `SYNC_STAGING_MAX_AGE` (24
  hours), deleting its staged text; a batch that was ended, published or abandoned has none. While
  `john run` is stopped nothing runs `recover`, so the text can outlast 24 hours until the next
  start. Erasing a source event also removes its staged copy (migration 013 triggers). This was
  left unchanged on purpose.
- **Too many refused items stop the publication.** More than 50 refused by the store in one
  publication, or at least 5 and over a quarter of its staged events, is treated as a provider
  or adapter fault: the batch is not published, the cursor stays, and `/status` shows `sync
  failing (invalid_input xN)`. The batch is retried with backoff and fails the same way until
  the cause is fixed. Items an *adapter* set aside while staging do not count toward this (D3.20b):
  six poison mails among fourteen good ones publish the fourteen and leave six open rows. They are
  bounded only by `SYNC_BATCH_MAX_ITEMS` rows per batch, which fails the batch as
  `budget_exhausted` while staging.
- **Forget and erase.** Forgetting a connection deletes its quarantine and sync-state rows.
  Erasing an event deletes the quarantine row for the same revision, and any row of the same
  provider object with the same content hash. Rows an adapter set aside for the object (no hash,
  a made-up revision such as `rejected:<seq>`) are deleted by provider ID in the same erase
  transaction (`erase_event_body`), and a reject for an object the owner erased, in this database
  or in the deletion manifest, leaves no row at all (D3.20b).
- **Retry timing.** `source_sync_state` holds the last attempt and success, the last failure
  category, consecutive failures and `next_due_at`: 60 s doubling to a 1 h cap, each delay
  shortened by a random factor of 0.75 to 1. A success clears the failures. A run that loses a
  race to another run records the attempt only. The `john run` supervisor (D3.7) will read
  `next_due_at`; nothing reads it yet.
- **An over-cap rebuild** (more than 10,000 items or 100 MiB staged) fails with
  `budget_exhausted`, the cursor stays `rebuild_required` and nothing is truncated. Narrowing
  the scope is an explicit configuration change.

## `john run`: the runtime supervisor (D3.7, fixture mode)

`john run` is the one long-running process. It holds the instance lock for its database, so a second
`john run`, `john backup restore` or `john sync --now` is refused while it runs ("john run is active; it
will sync on its own" for the last). It reads its owner from `PA_RUN_OWNER` (or `--owner`) and its
database from `PA_DATA_DIR` and `PA_MODE` (or `--db`); `PA_RUN_*` settings tune the intervals.

While `john run` runs (and its app is on), the terminal is a client of it (AD-38 R7, H2a): a question
goes to `john run`'s one model user through the loopback app API, signed in through the terminal login
slot (`login-terminal.json`; nothing is shown or typed), for the local and the hosted model alike. A
change `john run` holds for the terminal is decided there (y/N, or the app code printed and read back),
and `/approve <id>` and `/deny <id>` use the app's approval routes while a person is at the terminal.
When the app is off or not answering the terminal says so in one sentence and never starts a model of
its own. Without `john run` the terminal works alone, as before. A terminal session ends after 12 hours
idle or 24 hours in all.

Start-up order: settings; in personal mode a `--db` outside the data directory is refused (the
storage gate and the manifest key belong to that directory), then personal mode is refused unless
`john doctor`'s storage checks pass (both before anything is touched; fixture mode leaves `--db`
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
- **Triage**, one job at a time, sleeping when none is due. It holds the model lock for one job and
  looks for a waiting owner question before the next, so a long backlog (a first mailbox read)
  never keeps a question waiting for the whole drain. A connection the local model refused (not
  running yet, wrong port) never reached it: the call is given back, the job returns to pending
  behind a backoff (1 minute, doubling to 16) and the drain stops; the `triage` line reads
  `failing (model unavailable ...)`. A failure that reached the model (an HTTP status, a timeout, a
  dropped answer) still ends the job, and nothing is asked twice for the same input.
- **Reminders and notices** every 30 s through the Outbox; an `unknown` action is never sent again
  and is only reconciled from exactly one matching provider record, asked again with a doubling
  delay.
- **Owner channel**: the Telegram poller in a worker thread (poll length `PA_RUN_TELEGRAM_POLL_TIMEOUT_S`,
  5 s). Any failure restarts it with backoff; a 409 (another poller or a webhook) is shown. A
  start with no channel (no token, no pairing, a paused connection, a keyring fault) is retried
  by the supervisor itself: the poller, outbox, ask and prepare tasks start when it opens, and
  `john run` prints one line after `started` saying why Telegram is off and which `john` command
  fixes it. A rejected token stops only the poller; the channel is opened again from the keyring
  every five minutes, so a fixed token works without a restart. The `channel_updates` line counts
  updates the poller could not handle and updates it dropped by reason (counts only).
- **Backups** every `PA_RUN_BACKUP_INTERVAL_H` (24), keeping `PA_RUN_BACKUP_KEEP` (7), scheduled from
  the newest backup's timestamp so a restart does not repeat one. A failure is shown and retried
  an hour later; it never stops anything.
- **Prune** once per `PA_RUN_PRUNE_INTERVAL_H` (24), with or without an owner channel: owner
  channel receipts, expired observations, and finished sync batches older than 30 days (the newest
  per connection and query, and the last publication, stay). Source events and bodies are not
  pruned here.

Health is content-free: a category or an exception class name, plus the fixed message of a
Telegram client failure or a Google sync failure when it is a plain sentence (letters, digits and
basic punctuation, no URL, query string or token-like run); any other message is never shown. The supervisor
keeps it in `RuntimeHealth.status_lines()` and in `<database>.run-status.json` beside the
database (state `running` or `stopped`, plus the lines). `/status` shows them (D3.14): see
[`/status` runtime line](#onboarding-real-sources-and-status-health-d314-part-a).

Shutdown (Ctrl-C, SIGTERM or SIGBREAK): new work stops, work in flight gets `PA_RUN_SHUTDOWN_GRACE_S`
(10 s), the rest is cancelled, then the store closes and the lock is released. Cancellation lands
at an `await`, never inside a write transaction, so a cancelled sync slice publishes nothing and
the next run resumes its staged batch. Blocking calls (Telegram HTTP, a backup, a notice send) run
in worker threads and cannot be interrupted: a stop waits for the one in flight.

If building the owner channel fails at start (a paused pairing, a keyring error), `john run` goes on
without it and shows `owner_channel: failing (<category>)`.

`john sync --now <connection>` runs one foreground pass and needs the same adapter.

### Not built yet, and known limits (owner steps or later slices)

- **Real provider adapters** are registered by D3.14 (below): Gmail and Calendar from the
  keyring, WhatsApp from a bridge and a chat selection. A connection whose adapter is not ready is
  shown as `not ready`. WhatsApp is read through the text-mode bridge once the device is paired
  (`pa.connectors.neonize_bridge.WhatsAppBridgeSupplier`); before that the slot is `not ready`.
- **Restart behaviour.** A restart runs nothing before the persisted last attempt plus the
  interval, and resumes a staged batch after the retry delay. There is no catch-up of a missed
  schedule beyond that. `reapply_retractions` at start-up is part B of D3.14.
- **A stale run-status file after a crash** keeps `state: running`; `/status` and `john status`
  believe it only while the instance lock is held (D3.14).
- **Other writers that bypass the lock:** `john telegram run`, the owner CLI verbs (`john inbox`,
  `john approve`, ...) and `john backup create` open the database without the instance lock. Do not
  run them against a database `john run` has open until they take it too.
- **The wrong-account check** at `john connect` and at run time is in (D3.14, see below); the check
  inside consent and inside `set_connection_state` is D2.9's.
- **A first real run on the owner's machine** (owner steps). Autostart is `john service` (D11.3c, below).
- **Deferred from the re-review:**
  - A provider-name denylist cannot separate roles. A future WhatsApp control chat needs a role
    marker on the connection, not a provider name (today only `telegram`, matched after
    `strip().casefold()`, is kept out of sync, also by `john sync --now`).
  - A hung provider call holds a sync concurrency slot, so adapters must carry their own timeouts.
  - Between the data-directory check and the open, a junction swap could redirect the path; this
    needs local write access to the data directory.
  - An embedded NUL in `--db` raises a traceback (it fails closed).
  - A damaged `last_attempt_at` is tolerated (clamped to one interval, an unreadable row is
    treated as absent); a far-future stored `next_due_at` (backoff) is still honoured as written.

## Onboarding, real sources and `/status` health (D3.14 part A)

A fresh machine, in this order (the full guide with every step is [`setup.md`](setup.md)):

```powershell
john setup --owner <owner>                  # data folder, database, manifest, identity, owner
john google import-client <client_secret.json>; john google consent
john telegram import-token; john telegram pair --db <pa.db> --owner <owner>
john connect gmail; john connect google_calendar; john connect telegram
john run --owner <owner>
```

- **`john setup --owner <id>`** makes the private data folder, then opens the store through the same
  start-up path as `john run` (storage checks first in personal mode, the instance lock, the deletion
  manifest and its key, `synchronise_on_open`, the instance identity) and creates the owner and the
  owner entity (a `person` entity named "Owner"). Idempotent. Refuses a data folder or database
  inside the repository, and a personal-mode machine whose storage checks fail, before anything
  but the empty private folder exists. Refused while `john run` runs.
- **`john connect <provider>`** also takes the instance lock. Gmail and Calendar need consent
  (`google_client_id`, `google_client_secret`, `google_refresh_token`, `google_granted_scopes` in
  the keyring) and ask Google which account the credential belongs to (`users.getProfile`, the
  primary calendar's own ID); that account is the connection's `provider_principal`. A second,
  different account while another is connected is refused (`permission_denied`, no address in the
  text), and so is an account other than the one a consent recorded (`google_principal`, written by
  D2.9's consent). A forgotten connection is history: connecting again makes a new
  connection with its own ID. WhatsApp: `--list` shows the hashed chats the bridge log saw,
  `--chat <ref>` selects them (stored as hashed references in `whatsapp\selected-chats.json`) and
  the account principal is the sender reference of the owner's own messages in the log (none or
  several: refused). Telegram: confirms `john telegram pair` registered the control connection, and
  registers it if the keyring has a pairing but this database has no row.
- **The owner alias.** `FactPublishingLinker` publishes a temporal fact only for an alias that is
  confirmed, and `IdentityService.confirm_alias` needs evidence: a retained event authored by the
  handle on that connection. A new connection has none, so the alias is `pending` until such an
  event exists; `john connect` re-run, or `ProductionLinker` at the moment it publishes, then
  confirms it from the first such event. The handle is derived, never typed: the Gmail address
  (lower case, an author only on a message Gmail labels SENT) or the WhatsApp sender reference.
  Calendar events and the Telegram control channel carry no author, so they have no alias. With
  Gmail synced on INBOX only, the first owner-authored message is a mail the owner sends to
  themselves (it carries INBOX and SENT).
- **Production linker.** `john run` triages with `ProductionLinker`: one `FactPublishingLinker` per
  handle, chosen by the connection a window came from; a connection with no handle links without
  facts. The alias is confirmed under an owner-channel context issued by the wiring; a failure to
  confirm leaves the fact unpublished and never blocks the obligation.
- **Registry.** Gmail and Calendar factories wait for the keyring (`requires_secrets`) and build
  `GmailAdapter` and `CalendarAdapter` from lazily created, loop-owned HTTP clients; building makes
  no call. The Telegram connection has no slot and the supervisor never syncs it.
- **WhatsApp: where the bridge runs.** Decision: a task inside `john run`, not a second
  `john whatsapp run` process. One process holds the instance lock, the Neonize session file and the
  log writer, a stop is one graceful shutdown, `NeonizeBridge.read` reads in-process connection
  state that a second process could not share, and there is nothing for the owner to remember to
  start. **Built since (D3.21, AD-31):** in personal mode `john run` creates the bridge supplier
  of the paired account (`WhatsAppBridgeSupplier`, `src/pa/app.py`), and the bridge has a text
  mode (`BridgeMode.TEXT`) behind the storage gate. The slot reports `not ready` until
  `john whatsapp pair` has written a session. A first live sync on a paired account is still an
  owner-run step that has not been done ([release-v1.md](archive/release-v1.md)).
- **`/status` runtime line.** The reply has a `Runtime:` line after the header. It reads
  `<database>.run-status.json` and probes the instance lock: `Runtime: running` (with `, N
  failing` and up to two `! <component>: ...` health lines, the rest counted) while the lock is held,
  otherwise `Runtime: not running (stale: last recorded <state> at <time>)` or `(no run recorded)`;
  a stale file's lines are never shown. Lines are cleaned and clipped; the reply stays within 12
  lines (connections give up room first).
- **Per-message prune removed.** `OwnerChannelLoop.process` no longer deletes receipts; the
  supervisor's periodic `prune_receipts` is the only prune (its stat still counts what it removes).
- **Fixture mode never touches a real provider (review round).** Fixture mode skips the storage
  gate, so `john connect gmail|google_calendar|whatsapp` is refused there (`permission_denied`: put
  `PA_MODE=personal` in `.env` first) and `john run` registers no real Google client and no WhatsApp
  slot in fixture mode. A test hands in fakes through `RuntimeSeams` and `OnboardingSeams`; that is
  the only way to have a source in fixture mode. `PA_TELEGRAM_MINIMAL_REPLIES` is read from `.env`
  like `Settings` (it was not before).
- **The account behind the credential (D2.9 wiring).** `john connect` uses
  `google_auth.check_reconsent_principal` and `PRINCIPAL_KEY`, reads connections through
  `list_connections` (both Google providers together: one credential serves both), and resumes a
  revoked connection through `set_connection_state(verified_principal=...)`. It also records, per
  connection, a SHA-256 of the refresh token it verified (`google_connected_token:<connection id>`
  in the keyring). At run time the Google factories build an adapter only while the credential is
  still that connection's account: `PRINCIPAL_KEY` (what `john google consent` verified) must name
  the connection's account, or, when none is recorded, the stored token must be the hashed one.
  Anything else is `not ready` and nothing is read, so consenting as another account can never
  ingest its mail under the first account's connection. The check also runs **before every
  fetch** of a built adapter (`_CheckedAdapter`), because the token source re-reads the keyring
  whenever an access token lapses: a consent as another account while `john run` is up fetches
  nothing, abandons the batch, moves no cursor and shows `not ready: the stored credential is not
  this connection's account`. `john google consent` is refused while `john run` holds the instance
  lock, like `john connect`. `john connect` hashes the credential before the provider names its
  account and again after; a difference registers and records nothing. A failed alias
  confirmation at connect prints its category beside `pending`. After a routine re-consent of the *same*
  account without a recorded principal, run `john connect` again to re-verify.
- **Smaller review fixes.** `/status` shows a status file's state only from an allow-list
  (`starting`, `running`, `stopped`, else `unknown`) and cleans it; `john connect --db` is checked
  against the repository like `john setup`; the linker forgives only `stale_revision`,
  `invalid_input`, `ambiguous` and `source_unavailable` while confirming an alias, counts them
  and shows `owner_alias: owner alias not confirmed (...)` among the health lines (any other
  failure propagates); `john connect whatsapp --remove <ref>` takes a chat off the selection;
  `john telegram run` prunes replay keys at start and after every batch; the selection file and the
  status file are read up to 64 KB only; `/correct` records against the owner entity `john setup`
  made (`build_telegram_channel` looks it up).
- **Deferred (recorded, not done):** re-publishing a fact when an alias is confirmed after the
  obligation was linked; connection IDs from a short hash of the account (a random suffix later);
  splitting `onboarding.py`; a better home for `ProductionLinker`; a `john forget` command; a
  text-carrying WhatsApp bridge mode.

## Retrieval profile and the dense lane (D4.9, AD-26)

`PA_RETRIEVAL_PROFILE` is `lexical` (the default and the reference: the whole-message lexical
projection, unchanged) or `hybrid` (the chunk index's lexical lane plus a dense lane, fused by
Reciprocal Rank Fusion). Anything else is refused at start-up. `ContextBuilder` takes
`retrieval_profile` and `chunks` (a `ChunkIndex` built with a `DenseIndex`); the hybrid profile
without them is `invalid_input`. `john run` passes the setting to the specialist's builder since
D4.13 (section at the end of this file); `agents/output_gate.py` only re-validates a selection and
retrieves nothing. Two more settings: `PA_EMBEDDING_MODEL` (default `nomic-embed-text`)
`PA_EMBED_QUERY_TIMEOUT_S` (default 5) and `PA_DENSE_MIN_COSINE` (default 0.2, see below).

- **Embedding model.** `nomic-embed-text` through the local Ollama (`ollama pull
  nomic-embed-text`), loopback only: `OllamaEmbedder` refuses any other host at construction and
  before every request, allows only `/api/tags` and `/api/embed`, ignores proxy variables, follows
  no redirect and never retries. It sends `truncate=false`, so an over-long chunk is an error, not
  a silent cut. It sits beside the agent model on the one GPU: embedding a batch of 50 is a short
  job, and nothing else is queued behind it.
- **Timeouts and the circuit breaker.** A search waits at most `PA_EMBED_QUERY_TIMEOUT_S` (5 s) on
  the digest check, the dimension probe and the query vector; embedding documents at index time
  keeps its own 30 s. The first call after the embedding model may have been unloaded (the first
  in the process, or none succeeded for Ollama's 5-minute `keep_alive`) waits
  `PA_EMBED_COLD_TIMEOUT_S` (default 30) instead: reloading it took 13.7 s in the embeddings probe,
  which the 5 s timeout cut off, so the first search after idle used to be lexical (D4.4r; chosen
  over a pre-warm, which would load the second model on every idle-to-busy change whether or not a
  search follows). After any embedder failure the embedder is not called at all for 60 seconds
  (by a search or by indexing), so a stopped Ollama costs one timeout, not one per query, and
  every search in that window is lexical and marked `embedder_unavailable`. The first call after
  the window tries again. Only an unreachable embedder trips it: a malformed query vector does
  not.
- **A bad chunk cannot starve the rest.** If the embedder rejects data (a 400, 413 or 422, a
  non-finite, zero or wrong-shape vector), `embed_pending` halves the failing batch until the
  bad chunk is alone, embeds everything else and skips that chunk: it is not offered again by
  this process while its text is unchanged, counts in `pending` and `skipped`, and does not keep
  the generation open (`complete` means nothing embeddable is left). A whole run (all its
  batches together) spends at most 64 rejected embedder calls isolating bad chunks, so a run
  in which much is rejected makes progress across runs. Known-bad chunks are walked past,
  never retried and never evicted, so more than 200 of them cannot starve the good chunks
  behind them. No data fault opens the circuit breaker. The skip list is in memory: a
  restart retries.
- **Index generations.** Vectors (`chunk_vectors`, float32, L2-normalised, migration 022) belong to
  a generation of (owner, model, **model digest**, dimension, prefix scheme, chunker version). A
  re-pulled model has a new digest and starts a new generation: it is rebuilt lazily by
  `DenseIndex.embed_pending`, which embeds in batches of 50 with no transaction open and writes
  each batch in one short one; when the new generation is complete the old one is deleted. A search
  reads exactly one generation, the one that matches the current embedder.
- **Catching up.** `ChunkIndex.index_missing_personal(ctx)` indexes eligible events that have no
  chunks (repeat until it reports 0) and, with the dense index, embeds them. The supervisor
  should call it after each sync publication; it does not yet. `ChunkIndex(store, dense,
  embed_on_index=True)` also embeds at the end of every `index_personal` and `index_texts`.
- **Degraded, never failed.** If Ollama is stopped or the model is missing, indexing still stores
  the chunks (their vectors stay pending) and a search returns the lexical lane's result marked
  degraded. The reasons are `embedder_unavailable`, `no_generation` (a new model with no
  vectors yet), `missing_vectors` (some scoped chunk has none), `lexical_scan_capped` and
  `dense_scan_capped` (more than 512 lexical matches or 8,192 scoped vectors) and
  `lexical_query_truncated` (more than 8 distinct words: the lexical lane gets the first 8, the
  dense lane embeds all of it; the `lexical` profile alone still refuses such a query). Only a
  query with no alphanumeric word, or a word over 64 characters, is an error. The history
  evidence result is `incomplete` whenever it is degraded or an eligible event is not yet
  chunked (and embedded, with a dense generation in use). The context builder's
  `build_with_provenance` returns the profile and the reasons beside the built context, and
  `ContextTrace.retrieval_profile` records the profile.
- **Similarity floor.** The dense lane only offers chunks whose cosine to the query is at least
  `PA_DENSE_MIN_COSINE` (default 0.2, `DEFAULT_DENSE_MIN_COSINE`; `DenseIndex` refuses a value
  that is not a number from -1 to 1), so the nearest off-topic
  chunks are not always fused in. **The default is uncalibrated for nomic-embed-text.**
  `tests/local/test_dense_local.py` prints the cosines of relevant and irrelevant pairs
  (`cosine_calibration`): pick a value between `irrelevant_p95` and `relevant_p10`.
- **Crowding and hubs.** In each lane, and again after fusion, at most 2 chunks of one source
  (event or source ref) are kept and a chunk text that already appeared (an identical copy in
  another source) is dropped, before the lane is cut to its top 64 and before the result
  limit. One long email or page cannot fill the page, and a text copied into many sources
  counts once. A pin is exempt. (A per-connection or per-author cap was not added: with one
  source of evidence it would cut the result to three.)
- **Scope before ranking.** Owner, corpus, selected connections, retention, connection state and
  generation, the cutoff and `history_since`, expiry, owner commands and retraction are one SQL
  clause shared by the lexical lane, the dense lane, the identifier lookup and the final row
  fetch. A chunk outside it cannot enter either lane whatever its vector is.
- **Exact IDs.** At most two chunks in all may precede the ranked results as pins. A pin comes
  from an ID the trusted caller passes (`exact_ids`, `history_exact_ids`: a provider ID, event
  ID, source ref or obligation ID) or from a word of the query that has the shape of an event or
  obligation ID this system issues (`evt_` or `obl_` and 32 hex digits). Any other word in a
  query, a provider message ID included, pins nothing, because query words can derive from
  source text. A pin is looked up inside the same scope clause, so it cannot reach out of scope.
- **Erasure.** A vector is deleted with its chunk by a foreign-key cascade, so erasing a source,
  retracting it, forgetting its connection, expiring it and re-chunking changed text all remove
  the vectors in the same statement (`secure_delete` is on). No vector survives the text.
- **Known limits.** A dense-only hit has no query word to centre its excerpt on, so the excerpt is
  the first 512 characters of the matching chunk (a document chunk is about 1,024 characters and a message chunk can be 4,096). The query is embedded
  with the same model as the documents; a model the owner swaps starts a rebuild and searches are
  lexical and degraded until it completes. DEFER: a dense-only hit's excerpt starts at its chunk
  and cannot centre on the match; and an event whose text cannot be indexed (empty, over-size)
  is offered again by every `index_missing_personal` call, so the supervisor should rate-limit
  that call.
- **Evaluation (dev only).** `pa.evaluation.retrieval_eval.run_synthetic_evaluation` scores both
  profiles on 84 synthetic labelled queries (paraphrase, Portuguese/English mix, exact ID,
  temporal, distractor; personal and observation corpora) and `write_ragas_jsonl` writes the
  Ragas ID-based export. Offline it uses the fake embedder and proves the computation only; the
  real number is `uv run pytest -m local_model tests/local/test_dense_local.py -s` (owner's GPU
  session, `PA_EVAL_OUT` to keep the export outside the repository).

### Wiring recipe for the hybrid profile (for the D3.14 part B slice)

Today `agents/runtime.py` (line `ContextBuilder(self.store, self.clock).build(...)`) and
`agents/output_gate.py` (`ContextBuilder(self._store, self._clock)`) build the lexical default.
To honour `PA_RETRIEVAL_PROFILE`, build one retrieval stack per process and pass it to both:

```python
from pa.memory.chunk_index import ChunkIndex
from pa.memory.dense import DenseIndex, OllamaEmbedder
from pa.ops.config import RetrievalProfile

embedder = OllamaEmbedder(
    settings.ollama_url,
    settings.embedding_model,
    query_timeout_s=settings.embed_query_timeout_s,
)
chunks = ChunkIndex(  # one instance: it holds the breaker and the skip list
    store, DenseIndex(store, embedder, min_cosine=settings.dense_min_cosine)
)
builder = ContextBuilder(
    store,
    clock,
    retrieval_profile=settings.retrieval_profile,
    chunks=chunks if settings.retrieval_profile is RetrievalProfile.HYBRID else None,
)
```

Pass `min_cosine=settings.dense_min_cosine` to `DenseIndex(...)` as well.

- Share the one `DenseIndex` (so one circuit breaker covers search and indexing) and close the
  embedder (`embedder.close()`) at shutdown. With the `lexical` profile build no embedder at all.
- After each sync publication the supervisor calls `chunks.index_missing_personal(ctx)` until it
  reports `indexed == 0`. Run it outside any write transaction and at most once per sync; it
  embeds at the end of the call when `embed_on_index` is true.
- Read the retrieval record from `builder.build_with_provenance(...)` where the degraded reasons
  matter; `ContextTrace.retrieval_profile` is set by the builder.
- The hybrid profile needs `ollama pull nomic-embed-text`; without it every search is lexical and
  marked degraded, never an error.

## Calendar projection (D3.15)

A calendar change becomes busy and free time the assistant can check without a model call and
without reading the event's text. `materialize_jobs` projects each `calendar_change` into
`calendar_slots` (migration 023) in the same transaction as its `event_routes` row; there is no
triage job.

- **What a row holds.** UTC start and end, the source zone, the all-day date range, status
  (confirmed, tentative, cancelled), transparency (busy or free), the source event ID and the
  connection generation. There is no title or description column, and the projection reads only
  the adapter's header lines (before the first blank line), never the author's text.
- **Current state.** Only the head of `source_heads` is projected. An older revision published
  late is routed `calendar/superseded_by_head`. A cancellation keeps a row without times. A
  provider delete (retraction) and an erase (owner erase, forgetting the connection) remove the
  row by trigger. A head that cannot be parsed removes the object's row (`unprojectable`).
- **Queries.** `CalendarProjection.busy(ctx, start, end)` merges overlapping and touching slots
  (busy wins over tentative); `free(ctx, start, end, min_minutes)` returns the gaps, and a
  tentative slot blocks unless `tentative_blocks=False`. A window is at most 31 days. An all-day
  event blocks the owner's whole Europe/Brussels day (23 h on 29 March 2026, 25 h on 25 October
  2026). Slots of a paused, revoked, forgotten or re-generationed connection do not count.
- **Recurring series.** The adapter lists with `singleEvents=true` (Google allows `syncToken`
  with `singleEvents` when every request of the listing repeats the same parameters, and it
  forbids `timeMin` and `timeMax` with a sync token), so the provider expands each series: one
  row per occurrence, a moved occurrence replaces its slot, a cancelled one frees it, and RRULE is
  never interpreted. The Google docs do not say how far an unbounded series is expanded, so the
  projection keeps an occurrence only within 400 days of the event that delivered it
  (`beyond_horizon` otherwise). The fingerprint changed, so an existing cursor rebuilds once.
- **Transparency.** The adapter writes `transparency: opaque|transparent` into every live event's
  header from the provider field; only an exact `transparent` frees the time. A body stored
  before this change has no such line (it counts as busy), and the same revision re-read with the
  new header would be refused as different content: re-read the calendar into a fresh database.
- **A resume.** A pause or re-authorization moves the connection generation, and a rebuild of the
  source redelivers unchanged revisions that keep the old one. `materialize_jobs` therefore
  rebuilds an active connection's slots from `source_heads` (same provider account only; erased
  and retracted heads stay out) and re-projects heads skipped as `connection_moved_on`, so slots
  are visible again after the next sync pass, not before. A pass handles at most 500 heads and a
  settled connection costs one indexed query, no projection. A head written by another account
  than the connection's now is terminal: its route becomes `principal_changed`.
- **Another account.** Changing a connection's provider principal deletes its slots (migration 023
  trigger), and every read requires the slot's event to carry the connection's current principal,
  so the old account's time is never served as the new account's.
- **Hostile or odd dates.** The Calendar adapter sets an invite aside (quarantine, identifiers
  only, the feed carries on) when a start, end or original start is outside the years 1970-2200;
  rejecting it in the wire validators would have failed the whole page instead. The projection
  repeats the check on stored bodies, so a body from an old database or another adapter becomes
  the route reason `unprojectable` and never an exception that would stop job materialization. An
  event whose end equals its start is `zero_length` and blocks nothing. Query windows outside
  1970-2200 are `invalid_input`.
- **Read the coverage.** Every report carries `coverage`: `excluded_connections`,
  `pending_updates` (a newer head not projected yet), `recurring_series` (a master that still
  arrives with RRULE text) and `horizon_end` / `beyond_horizon` (the window reaches past the
  400-day series horizon of the series refreshed longest ago). `excluded_connections` ignores a
  connection whose hidden slots are all transparent. An answer with a non-zero coverage is a lower bound on what is busy,
  never proof that the owner is free.
- **The specialist tool.** `calendar_busy(start, end)` on the pinned context server returns the
  same typed slots (start, end, kind, all_day) and coverage, no titles. A handoff may add it to
  its domain's tool set (`allowed_tool_ids`) in every condition (plan 24.4: current Calendar
  checks); the runtime binds the lookup to the trusted owner, so the model's only inputs are the
  two window bounds and an extra argument such as an owner is denied.
- **Planning.** `repair_schedule` takes pinned fixed appointments and does not read the
  projection; the specialist handoff that offers `calendar_busy` is the only reader (D3.14b).
- **Not done (recorded).** Busy and free is advisory: a third-party invite can mark itself
  transparent and so not block time. The tool is not scoped per handoff to chosen connections.
  Budget errors can be used as a lever to learn how many slots exist (a lower tool cap than the
  wire guard, about 80, would reduce it). A revival after a resume can briefly show an event that
  was deleted at the provider until the next sync. The route reason rewrite after a rebuild loses
  the original skip audit. `jobs.py` imports the projection inside functions because of a cycle.
  The production handoff builder does not add `calendar_busy` yet (D3.14b).

## Connection lifecycle and manifest hardening (D2.9; AD-16, AD-27 item 8)

- **Forgotten is terminal.** `set_connection_state` refuses any move out of `forgotten`
  (`permission_denied`, "consent again as a new connection"). Forgetting erased the connection's
  sources and its sync position; a new consent is a new connection with its own ID and a rebuild.
- **Re-consent by another account is refused.**
  `john google consent [--db <pa.db> --owner <id>]` reads the account from Gmail's
  `users.getProfile` with the fresh access token and compares it, before storing anything, with
  every account on record: the owner's live (not forgotten) Gmail and Calendar connections in
  the database, and `google_principal` beside the stored credential in the Credential Manager.
  A different account is `permission_denied` and the keyring is left as it was; the message
  carries no address. A credential that is already stored with no account on record anywhere
  (every install made before D2.9, run without `--db`) fails closed: the command says to pass
  `--db` and `--owner`, or to delete the stored `google_*` entries and consent again. On
  success the revoked connections are resumed (a deliberately paused one stays paused, an
  active one is only checked again) through
  `set_connection_state(..., verified_principal=...)`, which refuses a different account again,
  so another account never inherits a connection's cursor, aliases or evidence. Refusing rather
  than silently making a new connection is deliberate: the keyring has one Google credential
  slot, so adopting the other account would swap the token under a live connection.
  To change accounts: forget the old connection(s), then run the consent with `--db` and
  `--owner`, and add `--replace-recorded-account`. Without that flag a different account is
  always refused, because a stale copy of the database or a wrong `--owner` shows the same
  picture (no live Google connection) while the real database has a live one that would then
  read the new mailbox. The flag is honoured only when the database shows no live Google
  connection and the recorded `google_principal` is the account of one of the forgotten ones;
  the command then prints that the recorded account (masked, like `s***@e***.test`) is being
  replaced, and the new account takes its place only after it has been verified. A consent that
  is denied, times out or fails leaves the keyring as it was, and a forgotten connection of
  some other account proves nothing about the recorded one. The principal is not cleared when
  a grant is discarded, because a credential without its account on record would let any
  account in. Without `--db` the stale principal keeps refusing, which is the safe direction;
  deleting the five `google_*` entries for service `personal-assistant-agent` (the fifth is
  `google_principal`) is the manual way. `john whatsapp pair` does not touch a
  connection record in this code; the supervisor (D3.7) that re-pairs must pass the verified
  account to `set_connection_state` the same way.
- **Erasure survives a re-consent under a new connection ID.** Besides the connection-keyed
  lines, the manifest now writes account-keyed ones: an HMAC of (owner, provider, principal,
  provider ID, revision) per erased event, and of (owner, provider, principal) as a marker when a
  connection is forgotten. Forgetting a connection writes one account-keyed line for every event
  it held, so the same account consenting again cannot bring that history back. It is not banned:
  a message the assistant never held, or a new revision of an erased one, is accepted. Principals
  compare case-insensitively and without padding.
- **What opening a store costs.** Applying the manifest on open used to check every stored event
  (about 38 s at 100,000 events in the review). A small MACed file beside the database,
  `<pa.db>.manifest-applied`, now records which manifest state, event sequence, counts of erased
  events and forgotten connections, and instance ID were checked last. With all of them unchanged
  the open computes no digest; with only new events it checks just those; a new manifest line (an
  erasure, in this process or another), a different erased or forgotten count, a restore, or a
  missing, damaged or foreign-key watermark means one full pass, because a keyed digest cannot be
  turned back into the event it names. Measured here (Windows, synthetic data, 20,000 events):
  full pass 1.8 s (about 90 microseconds per event, so roughly 9 s at 100,000), unchanged open
  0.10 s, open with one new event 0.10 s, the open after one erasure 1.7 s (a full pass). A
  forgotten connection's account-keyed lines are recomputed only when its batch is not already
  complete (connections forgotten before D2.9 are backfilled on each full pass).
- **Objects, not only revisions.** Gmail can re-add an erased message as a new revision
  (`readded:<historyId>`). An erase therefore writes four lines: the revision and the provider
  object (owner, connection, provider ID), each also keyed by account. `is_object_forgotten`
  (and `is_object_forgotten_by_principal`) answer for any revision. Erasing a message erases
  every other stored revision of the same provider object in the same flow (one transaction,
  the scrub, then the manifest lines), and reapply on open and restore erases the revisions a
  copy still holds. `is_forgotten` stays revision-level. **The event intake path does not ask
  `is_object_forgotten` yet**: until the integration with D3.12 wires it, a re-added revision of
  an erased message is accepted at intake and erased at the next open.
- **One writer at a time.** Appends take an OS lock on `deletion-manifest.jsonl.lock` (`msvcrt`
  on Windows, `fcntl` elsewhere) for the read-tail, append and fsync; a lock held for more than
  10 seconds is `source_unavailable`. The lock file stays in place; the OS drops the lock if the
  holder dies.
- **Chain and head.** New lines carry a `chain` value and `deletion-manifest.head` records the
  highest sequence and chain, MACed with the manifest key. Opening the manifest fails closed
  (`verifier_failed`, "cannot be trusted") on a deleted, reordered or edited line, on a head that
  is ahead of the file (a cut-off tail), and on a missing or invalid head once chained lines
  exist (lines this key did not write count too). An authentic head only exists while this
  install's key epoch is the current one, so a line forged into a foreign `key` line, which
  would make everything after it unverified, is refused. Lines written before D2.9 have no
  chain: they are a legacy prefix, accepted as they are, and the chain starts after them and
  covers their bytes. After a key replacement the old head and lines are another key's and do not
  verify. The first append of the new key writes, before its lines, a head that says "my epoch
  starts after line N" (`epoch_after`, MACed); a crash between that head and the final head
  leaves either the file still ending at line N or this key's own verified line right after it,
  and both open (also when the loss is accepted again). Only a head carrying that field is
  excused from the epoch rule, and only in those two shapes.
- **Keyring high-water mark.** After each append batch the Credential Manager also holds the
  sequence and chain of the last chained line (`deletion_manifest_mark`). The manifest, its head
  and the backups sit in folders an attacker with file access can rewrite together; the mark is
  out of their reach. Opening refuses a manifest shorter than the mark, one that disagrees with it
  at the mark's sequence, and a missing or invalid head while a mark exists, so deleting the head
  and cutting the file back no longer opens. An install made before the mark existed, or whose
  mark write failed and was only logged, gets its mark from the head the next open verifies
  (never from a read-only open; it takes the manifest file lock, re-reads the mark there and
  never lowers it, and waits for the next open if the lock is busy). A mark write that fails is
  logged and does not fail the append, so truncation of the lines after the last good mark goes
  undetected until the next successful append or backfill writes the mark. A foreign `key` line
  forged onto the tail makes the manifest refuse to open (fail closed) rather than be treated
  as a lost key. Limits: nothing protects the file before its first chained
  append and that open (no mark yet) or an edit to a legacy line made before then, and restoring an
  older manifest, its head and the keyring entry together is a rollback no key can see (compare
  the sequence in a newer backup's sidecar). Copy the head file with the manifest.
- **Authenticated backup sidecar.** `<stamp>.manifest.json` is format 2: a MAC, derived from the
  deletion manifest key, covers every other field, so swapping in an older backup and editing the
  recorded hash no longer verifies. `verify` and `restore` refuse a sidecar whose MAC fails,
  that has none, or that is format 1 (taken before D2.9), unless given `--accept-unauthenticated`,
  which proceeds with a warning. After `--accept-lost-protection` (a replaced key) earlier
  sidecars fail their MAC too, so both flags are needed. Verifying on a machine that has no key
  cannot authenticate a sidecar and is refused the same way. The flag is
  `john backup verify <backup>.db --accept-unauthenticated` and
  `john backup restore <backup>.db --db <pa.db> --accept-unauthenticated`.

## Renewing an approval and effects on paused connections (D6.6)

**`john reissue --db <file> --owner <owner> <action_id>`** gives you a new approve line when the old
one is gone. The database keeps only the SHA-256 of the one-use nonce, and the approval-request
notice that held the clear value is redacted once it was sent, so a lost line cannot be read back.

- It works only for an action still `awaiting_approval` and inside its window. A new nonce is
  drawn, a fresh 10-minute window starts from now, and the previous nonce stops working at once.
  The command prints `Approve: /approve <action_id> <payload_hash> <nonce>` one time; copy it
  into `john approve` (the nonce stays in your shell history, as with any `john approve`).
- The action's content and payload hash do not change. Past its window an action is closed
  (`approval_expired`), not renewed: the assistant proposes again with current data.
- It is refused for any other state (`permission_denied`), for an unknown or another owner's
  action (`invalid_input`, the same answer for both), and while a recovery hold applies to the
  action's obligation, its source connection or its target connection.
- Each reissue writes one `approval_reissues` row: who (owner, channel `cli`), when, and the hash
  of the nonce it replaced. A clear nonce is never stored.
- There is no chat command, no tool and no model path for it; only the CLI can reissue.
- `john inbox` points to `john reissue <action_id>` when it cannot show an approve line.
- Reissue can be repeated without a limit (it is CLI-only and each one kills the previous nonce);
  the audit table shows every one.

**Development databases.** Migration 020 was edited in place before it was merged. A dev
database that already applied the earlier 020 must be recreated; the version number is the same,
so the migration runner will not apply the new text to it.

**Target connections.** An action now records the connection it acts on (a calendar move: the
calendar connection; an owner notice: the owner control connection) and that connection's
generation when it was proposed. Callers pass it as `target_connection_id` to
`ActionService.propose`. Both capabilities require it (`target_required`): a proposal without a
target is refused with `invalid_input`. Rows from before migration 020 have no target and are
dispatched as before.

- Pausing, revoking or forgetting a connection, or any change of its generation, cancels the
  actions that target it and provably sent nothing (`proposed`, `awaiting_approval`, `ready` and
  `known_not_sent`), with `cancel_reason = connection_unavailable`. A database trigger does this,
  so every code path that changes a connection gets it. A `known_not_sent` action is included
  because left at the old generation it would reserve its effect and block the same reminder or
  move for good.
- Actions already handed to a provider are left alone: `dispatching`, `unknown` and `confirmed`
  keep their state, and an `unknown` outcome is still never retried. Resuming a connection does
  not revive a cancelled action; the assistant proposes a new one for the new generation.
- The dispatch claim checks the same things again and refuses with `known_not_sent` (nothing sent,
  no attempt recorded):
  - a connection that is not active, or is held by recovery, is transient: the action keeps its
    state (`ready`), so it dispatches after the connection resumes or the hold is released. After
    a restore, release the target connection with `john recovery release connection <id>` as well as
    the obligation and its source connection;
  - a generation mismatch is permanent (the consent can never match again): the claim closes the
    action as `cancelled` with `connection_unavailable`, for `ready` and `known_not_sent` alike, so
    a fresh proposal can replace it;
  - an adapter that says it serves another connection than the action's target is refused with
    `permission_denied`, with no write.
- The same intent and payload proposed for a different target connection is `ambiguous`; it is
  never linked to the existing action. A due reminder that meets this (an action from before
  migration 020, with no target) is counted `ambiguous` and looked at again after its lease: a
  pending old action expires within 24 hours, then the next pass sends a targeted one once.
- An adapter must name the connection it serves (`EffectAdapter.connection_id`); the claim refuses
  one that names none or another one, with `permission_denied` and no write.
- A due reminder whose control connection is not active is **deferred**, not failed: nothing is
  proposed and the reminder is looked at again after its lease runs out (five minutes, the
  existing pass interval). Resume the connection and it is sent once. A reminder already stored
  as an action when the connection was paused was cancelled; after the resume the next pass
  proposes a new action for it. The pass report counts these as `deferred`.

## Learned workflows: discovery, approval and the ladder (D5.6b, fixture mode)

- **What it does.** A request that no approved workflow can serve can be explored once, by the
  owner's choice. Discovery opens a registered fixture site, records what it did, and distils an
  inactive candidate workflow. Nothing runs until the owner approves that candidate by its exact
  payload hash; after that the same request is replayed with no model call.
- **Read-only.** Discovery refuses a form or submit button with `formmethod`, `formaction`, `formtarget` or `target`, and a submit button tied to a form by `form=`. It requires at least one valid row between the typed airports and at most a quarter of rows invalid or about another trip, and at most 16 rows. Discovery uses its own browser profile and only GETs to the registered host. It
  refuses a search form whose method is not GET, and fails with `permission_denied` on any other
  host, popup, download, script request or tab that leaves the registered host. Every URL it opens
  is built by code from the registered host and a template over typed fields. The labeller model
  never supplies a URL, a host or a step.
- **Route over clicks.** Registered route templates are tried first. If the site only has a GET
  form, discovery fills it with the typed values, and when the page it lands on has a URL that
  encodes them, code infers the template, loads it once more to check that it shows the same
  region, and distils a single `goto`. A site whose results never reach the URL keeps the click
  path (`goto`, `fill`, `click`, `wait_for`, `extract_list`).
- **Page text is data, and is checked before it is used.** A test ID, class, id, label or button name that looks like a link or host (including internationalised hosts and decomposed spellings) is never stored as a locator and never shown to the labeller; an element carrying such an attribute is not offered. Each refusal is counted in `locators_flagged` on the trace. `john workflow show` quotes every locator value, caps it at 40 characters and labels it `[page text]`.
- **The labeller.** It sees a short list of elements that code offered, each with an ID that code
  made up and a capped sample value with links and host names removed. It returns one offered ID
  per slot. It runs with thinking off, no tools and its own budget, at most three calls per
  discovery. An ID that was not offered, a link or host name in its answer, a repeated or missing
  slot all fail the discovery as `verifier_failed`, without a retry. A schema failure gets one
  repair inside the three calls. A wrong choice that is a real offered ID is caught because code
  then reads every row through the chosen elements and needs valid flight records.
- **What is stored.** `workflow_discovery_traces` holds operations, hosts, path templates over
  typed fields, locator kinds and the hash of each ladder, structural fingerprints, request
  counts and the labeller's calls and tokens. It never holds row text, headings or notices. The
  locator values (a test ID, a class, a button name) are in the candidate workflow row that you
  approve. `workflow_ladder_requests` holds one cost line per request: rungs tried, the rung that
  ended it, model calls, tokens, milliseconds, outcome, and a hash and length of your phrase.
- **Commands.** `john workflow list|show|approve|retire --db <file> --owner <id>`. `show <id>
  <version>` prints the hosts, path templates, outbound typed fields, any `stop_before_effect`
  step, the steps and the payload hash. `approve <id> <version> <payload_hash>` approves only that
  hash. `show` lists, for each record field, the element it is read from (`provider <- test_id "provider" [page text]`), whether each step's page region was fingerprinted (`fingerprint: none (unproven)` otherwise), and where the version came from (a discovery trace, or the workflow a rung 2 candidate was copied from, "not yet tested on this site"). Approval is refused (`stale_revision`) for a version lower than the newest one approved, and approving a version retires every older candidate. A different hash is refused (`verifier_failed`), a version that is no longer a candidate is
  refused (`stale_revision`), and a changed candidate is a new version with a new hash. `retire` removes a workflow from use and from
  workflow memory.
- **Workflow memory.** An approved workflow is indexed in the `workflow` corpus as its family's
  everyday words, the site, the typed inputs and a step summary by operation, with no page text.
  A request finds it by retrieval over those words (a different phrasing finds the same workflow);
  the ladder then loads the nominee from the store and runs it only if that version is approved
  for this owner. Retiring a workflow expires its index entry and purges it.
- **The ladder.** Each request tries, in order: replay a retrieved approved workflow; re-parameterise
  an approved route workflow of another site in the same family as a new candidate (never approved,
  never run); a registered source (stub, D5.7); an owner demonstration (stub that records the
  request as waiting for you); discovery, only when you started it and a labeller is supplied. Only
  discovery can use model calls.
- **Measured here (scripted model, real headless Edge).** Replays used 0 model calls and 0 tokens;
  the first run on each fixture site used 1 to 2 labeller calls. The model time of the real
  `pa-qwen3.5-4b:8k` is not measured: that needs the orchestrator's `local_model` check.
- **Limits.** Pages with a consent banner or results hidden until a click on a banner need a `use`
  fragment and fail discovery as `source_unavailable`. Selects, multi-page results and live sites
  are out of scope. The labeller budget for a prompt is 4,096 estimated tokens (one per byte plus
  framing): a results row with more than about 30 offerable elements (the fixture rows have 15) is refused rather than cut.

## Runnable assistant, part B (D3.14b)

What `john run` gained after part A. Earlier sections that call these "part B" or "for the D3.14 part
B slice" are superseded by this one.

- **Intake honours erasure.** `EventRepository.is_listed_forgotten` asks the deletion manifest
  `is_object_forgotten` beside the per-revision question, so a new revision of an erased provider
  object (a Gmail `readded:<id>`, or an edit) is refused with `permission_denied` and no body is
  stored, even on a database that never held the erased row (a restored older copy). An empty
  delete of the erased object is never refused. The stale sentence in the `deletion_manifest.py`
  module docstring ("the event intake path does not consult `is_object_forgotten` yet") is wrong
  now; that file was outside this slice. Two older tests that asserted the opposite ("accepted by
  design") were reversed.
- **Retractions are reapplied at start-up.** The supervisor calls `reapply_retractions` once after
  recovering stranded claims and attempts, in one short transaction. `StartupReport` carries
  `retractions_reapplied`. A second start finds nothing to do.
- **`/accept <id>` and `/dismiss <id>`** decide an obligation in `proposed` state.
  - The router returns an `ObligationDecision` (not an `OwnerCommand`: `OwnerCommandKind` is a
    shared core enum) under the same rules as every command: owner handle and control chat from
    configuration, no forwarded, quoted, edited or replayed message.
  - `ObligationService.decide_proposed` moves it to `active` (and derives its reminder) or to
    `cancelled` (there is no `dismissed` state; the history reason is `owner_dismissed`), with a
    compare-and-set on the revision read when the command runs (`stale_revision` if it moves between that read and the write). The owner is not shown a revision: nothing ties the decision to what the notice or `/tasks` said, so an obligation can change between the notice and the accept. Accepting is refused (`invalid_input`) when the source was erased or retracted; dismissing stays allowed.
  - Any other state is answered "not waiting for a decision", an unknown or another owner's ID
    "No task with that ID. Send /tasks to see yours."
  - `/tasks` keeps `Open tasks (N)` for non-proposed tasks and lists proposed ones under
    `Proposed (M)` with both commands named. The minimal-replies reduction covers the new lines.
- **New-task notice.** After the reminders, each outbox pass calls
  `channel.new_task_notices.deliver_new_task_notices` when `RuntimeParts.announce_new_tasks` is
  true (the real wiring sets it).
  - It finds the owner's obligations with a `created` history row in the last 24 hours and no
    `new_task` notice, proposes one `notify_owner` action each (intent key
    `new_task:<id>:<revision>`, pinned to the obligation) and dispatches it through `Outbox`.
  - Text: kind, due day (or "due date unclear"), ID, `/why <id>`, and for an invitation both
    decision commands. It never carries a title, a quote or source wording, so
    `PA_TELEGRAM_MINIMAL_REPLIES` changes nothing about it.
  - A `ready` or provably unsent notice is retried (three attempts), an `unknown` one never is,
    nothing is sent during a recovery fence, and a paused control connection defers it.
- **Retrieval profile.** With
  `PA_RETRIEVAL_PROFILE=hybrid`, `john run` builds one `DenseIndex(min_cosine=PA_DENSE_MIN_COSINE)`
  inside a `ChunkIndex(embed_on_index=False)`; the lexical default builds nothing. The supervisor's
  `index` task chunks what sync published (`index_missing_personal`, at most four batches) and calls
  `embed_pending` once per pass, then waits 30 seconds when idle. A missing embedding model or a
  stopped Ollama shows `index_missing_personal: degraded, lexical only ...` (a note, never a
  failure) and clears when vectors exist. Not wired yet: `NextStepService` and `output_gate` still
  build the lexical `ContextBuilder`, so no model-facing search uses the dense lane in `john run`.
- **Planner and calendar.** `seed_d5_workflow(..., calendar_busy=True)` (the only handoff builder in
  `src`) adds `calendar_busy` to the tool scope; the runtime binds it to the handoff's owner. No
  code path in `john run` builds a specialist handoff yet, so this is exercised in fixture runs only
  (`tests/integration/test_planner_calendar.py`: a trip over a busy slot reads as a busy day).
- **Calendar patches.** `CalendarEvent.updated` outside 1970 to 2200 is unknown (`None`) instead
  of an `OverflowError` that failed the page; `project_event_in` swallows only `PaError`,
  `ValueError` and `OverflowError` from a body, so a defect rolls the transaction back.
- **Still not wired in `john run`:** proposing a calendar move and dispatching an approved action.
  The approval round trip is proven end to end in `tests/integration/test_end_to_end.py`, with the
  test acting as the planner and the dispatcher.

## Due dates (D4.10)

- **What it does.** When triage finds a time quote ("até sexta", "Friday 20 November", "amanhã às
  9h", "next week", "before Christmas"), code resolves it against the **message's own sent time
  and zone**, never the processing time, so a message handled three days late gets the same due.
  English and Portuguese, with or without accents; no model is involved. The obligation then
  carries a date or window instead of only the words, and its reminder is scheduled from it.
- **What the due looks like.** A deadline (a "by" or "até" word, or an obligation of kind
  `deadline` or `bill`) on a date ends at **23:59:59 local time that day** in the sender's zone
  (a date-only deadline). Other kinds keep a plain date as a whole-day window, a time as an
  instant, and "next week", "this weekend" or "before Christmas" as a window. The source's words
  stay as the label. Display is Brussels time.
- **What it will not guess.** A quote with two readings is either left unresolved (no due date, the
  label-only behaviour as before; the reason is in the log as `due quote left unresolved: <reason>`)
  or resolved to the likelier reading and marked **uncertain**, which shows as "Possible task -
  dates unclear" and does not move the reminder. Examples: "Friday or Saturday", "not Friday",
  "every Friday", "before Friday", a bare "Natal", a year more than two from the message's year.
  Uncertain: "next Friday" sent before Friday in the same week (the Friday of the following week
  is chosen), "Friday" sent on a Friday (a week on), "9:30" or "at 9" with no am/pm, "03/04", a
  date in the past, 02:30 on 25 Oct 2026 (the first 02:30, summer time), 02:30 on 29 Mar 2026
  (moved forward to 03:30).
- **Reminders.** An active obligation with a certain dated due is reminded at 08:00 Brussels time
  on its due day (an hour before an earlier due time); anything else keeps the next 08:00 digest.
- **Limits.** The quote is capped at 120 characters (a longer one is refused, not cut). Only the
  sender's zone is used for the day; a message with no zone is read in Brussels time and marked
  uncertain. Recurring quotes ("every Friday") are not due dates. Two messages with the same words
  on different days are different obligations (the creation key carries the resolved day).
- **Review changes.** A quote that points back in time ("last Monday", "sexta passada", "2 days
  ago") is never resolved to a future date. A negation anywhere in the quote ("can't do Friday")
  leaves it unresolved. A number the grammar did not read ("Friday 20") makes the result
  uncertain. A message whose sent time is outside 1900-2200 is left with the label-only due, and
  a fault in the resolver does the same, so a hostile timestamp cannot stall triage. A reminder
  for a due later today goes out before the due (an hour before it, or sooner when it is near),
  and a one-day window is shown as one date, a longer one as its first to its last day.
- **Keys.** Obligations stored before D4.10 keep the old creation key (the normalised quote
  alone). Only new resolved quotes carry the day (`quote|day`, with `|` and `\` in the quote
  escaped). This is accepted: the project holds fixture data only.

## Erase and delete corner cases fixed by D3.16 (migration 024)

- **Erase removes every staged copy of the revision.** When you erase a message, the staged
  copies waiting in a sync batch go too, found by the revision's identity (connection, provider
  object, revision) and no longer by the text. Before migration 024 a provider's conflicting
  rewrite of the same revision (different text, same revision) stayed readable in a batch that
  the circuit breaker had stopped. Another message with the same text, or another revision of
  the same object, still stays in its batch. Migration 024 only recreates the trigger; it
  changes no rows, and a database at version 23 is migrated on the next open.
- **A stranger's delete cannot bring a deleted message back.** A chat delete binds only the
  sender's own message. When a message arrives over a delete, the assistant now asks every
  recorded delete of that object, not only the latest one, and retracts the message if the
  author's delete is among them. Delivered as author's delete, stranger's delete, message, the
  message is hidden (text kept, never retrieved or triaged) as it already was in the other five
  orders. A stranger's delete on its own still removes nothing, and a stranger's delete that
  arrived before the message still does not hide it.

- **Navigation on a slow runner.** A failed `goto` in discovery or replay is recorded as a kind
  only (`timeout`, `interrupted`, `aborted`, `blocked`, `other`): never the URL, which may carry
  typed values, and never the browser's text. Discovery returns the kinds in order as
  `navigation_failures`, and `navigation_retries`; a failure message reads, for example, `the entry
  page did not load (timeout)`. After a blocked or aborted navigation the tab is given time to
  commit the browser's error page before the next navigation (counted by commit, not by address,
  because two blocked navigations in a row end on the same error-page address), since a navigation
  started while it is still on its way fails as `interrupted`. An interrupted navigation is retried
  once, to the same URL, and only inside the navigation budget; a timeout or a blocked route is
  never retried. While no page has been served yet, a navigation has a 10 s bound instead of 5 s (a
  browser that has just started), so a blocked probe ahead of the first real page does not use it
  up. The 15 s active timeout stays the outer limit and a replay shares that one cap across its
  whole plan, so a first page that takes 8 to 10 s leaves the later steps little time and ends the
  run as `budget_exhausted`, typed, not as a hang. If a failure message ends in `(timeout)` on a
  runner, the page was slow; `(interrupted)` twice means the tab kept moving.
- **Accepted limit of the navigation record.** The kinds and the retry are on the in-memory
  `DiscoveryResult` and in the failure message, not in the stored `DiscoveryTrace` (a new field
  there is a contract change outside this slice). Replay records the kind only in its failure
  message. Known and deferred: the replay raises its `PaError` inside the `except` block, so the
  exception's `__context__` still holds the browser's own text in memory; it is not stored or
  logged.

## Hardening bundle (D3.17)

- **A triage answer whose lease lapsed is kept.** The lease can run out while the model call is
  still open (a suspended laptop, a stalled call). The validated answer is now stored with its run
  before the lease check, and the lapsed worker links nothing and completes nothing. The next
  worker finds the stored answer and publishes it without calling the model, so the window is not
  lost and the "never re-prompt for unchanged input" rule still holds. Evidence is checked as
  before: an answer whose source was erased, retracted or whose connection changed is not stored.
  No schema change; it is the ordinary `runs` row with `status = completed`.
- **New-task notices are capped.** At most `PA_NEW_TASK_NOTICES_PER_HOUR` (10) go out in any
  rolling hour. When the cap is spent with tasks still waiting, one line, "+N more new tasks, see
  /tasks", is sent (at most one per hour). The N tasks it counts get no notice of their own;
  tasks created after the line are announced when the cap frees up. A line the channel refused is
  retried and covers nothing until it is sent. The line is a `notify_owner` action with template
  `new_task_overflow` and no obligation, so the receipt and reconcile paths treat it like any
  notice. A channel that keeps refusing it gets at most three dispatch attempts of the line per
  hour; the count and the first waiting obligation come from one read. The cap is read from the
  environment on each pass; `john run` passes nothing.
- **The replay `PaError` no longer chains browser text.** It is raised after the `except` block,
  so its `__context__` and `__cause__` are empty. This supersedes the "known and deferred" note in
  the learned-workflows section above.
- **Unknown-command reply** now lists `/accept` and `/dismiss`.
- **Heads-up reminder time.** `obligations.reminders.heads_up_time` gives 08:00 Brussels time seven
  days before a certain due that is more than 30 days away, else nothing. `ObligationService`
  inserts that second `obligation_reminder` job in the same transaction as the due-day reminder
  (on create, link, and accepting a proposed task). Each is delivered once, as its own
  `notify_owner` action with the usual reminder text (which names the due date); a revision change,
  a cancel or a retraction cancels both, because the cancel works on the obligation, not the job.
  `/tasks` lists obligations, so it shows no second row.
- **Chat deletes carry an author.** A contract test pins it for the fixture chat and WhatsApp
  adapters, and that Telegram has no delete to stage.
- **Help in the control chat.** `/help`, and any plain text that is not a command (a first
  "hello"), gets one fixed help message that names `/status`, `/tasks`, `/why`, `/accept`,
  `/dismiss` and `/help`. It never repeats what was typed and counts against the reply cap. A
  malformed slash command (`/help me`, `/frobnicate`) still gets "I did not understand that", and
  a bare "yes" still gets the approval explanation. A bare `/start` (what Telegram sends when a new user opens the bot) gets the same help;
  `/start <argument>` is not answered here.

## The learned procedure in next-step preparation (D7b)

The specialist (`NextStepService`) can be given a `ProcedureSource`. With none (the default) its
requests are exactly what they were before D7b. Two sources exist, both trusted code that the
model never sees or chooses:

- `PinnedProcedures(registry)`: the owner's D7 catalog, read through the episode's pins. The pins
  are taken when the episode starts and never re-read, so a version activated later is not used by
  that episode (an activation also moves the owner's epoch, so a run in flight stops with
  `stale_revision` instead of changing). Selection is D7's deterministic one over the stored
  obligation; only a **learned** version is injected (an authored one is the role instructions).
  An erased version is not in the pins, another owner's version is never a candidate.
- `FrozenProcedure(version)`: one validated learned version fixed by the evaluation (B2, B3).

**What the model gets.** The prompt `Prepare the pinned next step.` followed by one block: a fixed
label that says it is untrusted data and grants no tool, permission or address, then a JSON object
with the version's name, version, content hash and body. JSON keeps the body from closing or
imitating the label. The procedure adds no tool, changes no policy, creates no job. Before any
model call the block is counted against the 6,144-byte input budget together with the rest of the
request (instructions, the data the specialist reads, a reserve for schemas and earlier turns).
The block has its own 2,048-byte cap. A block that does not fit is refused whole with
`budget_exhausted` and the episode's claim is invalidated, as for other budget failures; it is
never cut. The wire guard remains the final authority. The count is of the escaped form (the
prompt travels as a JSON string, so each newline, quote or backslash grows). Only the learned
conditions (B2, B3) may carry a procedure: under C0, B0 or B1 the service injects none whatever
its source returns. A body that names a URL or an e-mail address is refused whole with
`permission_denied` before any model call, so the model is never handed a destination to repeat.

**Schedule repair.** With a procedure the repair goes through `repair_with_procedure`: the owner's
preferred window narrows the legal slots, and a preference that cannot be met keeps the plain
slot (it never becomes a block).

**Trace.** `SpecialistResult.constraints` gains `procedure <name>@<version>`,
`procedure_hash <content hash>` and, when the preference could not be met,
`procedure preference not met`. A dedicated `SpecialistTrace` field would be a contract change;
this is stored and replayed with the publication.

**Evaluation.** `procedure_ready` is true for every condition, because the seam exists. B2 and B3
need a learned procedure to be supplied:

```powershell
uv run john eval run <workdir> --manifests ... --sources ... `
    --learned-procedure <owner-a.json> --learned-procedure <owner-b.json>
```

Each file is a `SkillVersion` as JSON (learned, validated, no capability); its owner must be the
case owner (`owner_<persona_id>`). One file per owner; a case whose owner has none runs untreated
and its summary says `procedure_injected: false` and `condition_ready: false` (read from that
run's own captured requests, so a procedure held for some other owner proves nothing). Without any file the default conditions are C0,
B0 and B1; naming B2 or B3 then needs `--include-unready`, and a batch run that way lists them in
`unready_conditions` so a report can keep them out of contrasts; one untreated run in a condition
is enough to list it. Pass `batch.unready_conditions` to `build_report(unready=...)`, or the runs
to `build_report(runs=...)`: its own default otherwise only knows whether the seam exists.

`tests/local/test_procedure_local.py` (`-m local_model`, orchestrator only) runs two owners'
procedures on the real model and expects two different, code-computed slots.

## `john run` prepares and proposes (D6.7)

- **What runs.** A `prepare` task beside triage. It takes one active obligation revision of the
  trusted owner that has no preparation and no recorded failed attempt, builds the specialist
  handoff from the store (`pa.agents.handoff.HandoffBuilder`: the obligation's own source window
  and connection, tools `current_context` and `calendar_busy`, no browser, condition B1), runs
  `NextStepService.prepare` under an episode of its own (8 calls, 120 s, keyed by the attempt's
  request key, not the triage job's) and takes the same model lock as triage
  (`Supervisor.model_lock`, an `anyio.Lock`; a later model step takes the same one), so one model
  job runs at a time. Only the model run holds the lock: the proposals and the notice run
  afterwards in a worker thread.
- **Never twice.** The request key is `prep-<obligation>-r<revision>-a<attempt>`. A completed
  preparation is read straight from storage and finished (proposals, notice) with no new handoff
  and no model call; a crash or a shutdown in the middle of a call leaves a claim that
  start-up recovery invalidates, and the next pass records `budget_exhausted` without calling the
  model (the triage rule). Every attempt is a row in `runs` with `prompt_version = prepare-v1`;
  a failure carries `failure_stage = prepare:<obligation>:<revision>`, which ends preparation of
  that revision. The one exception is `stale_revision` (the owner's context moved during the
  call, for example a sync insert): that attempt is recorded with
  `failure_stage = prepare-retry:<obligation>:<revision>:<n>` and the next tick prepares attempt
  n+1 from a fresh handoff; the third stale attempt is terminal. Health shows `prepare: N preparation(s) ended in a typed failure since start`.
  To look: `SELECT status, failure_category, failure_stage FROM runs WHERE prompt_version =
  'prepare-v1'`.
- **The notice.** One `notify_owner` (template `prepared`, intent `prepared:<id>:<revision>`) to the
  control chat: kind, ID, status, counts, `/why <id>`. Its action row is the done marker; if the
  channel was down it is retried on the idle schedule (3 attempts) without another model call.
- **Effects.** A trusted planner (`PrepareDeps.planners`) may return an owner-approval action;
  `ActionService.propose` stores it `awaiting_approval` and the approval request (with the
  one-time code) goes to the control chat. `RuntimeParts.effect_adapters` maps a capability to its
  adapter; the outbox pass sends an approved action once, skips it when its obligation was
  cancelled, closed or revised since, and closes the obligation only on the verified receipt.
  Personal mode configures no planner and no adapter: nothing is proposed.
- **Known limits.**
  - A fact correction after preparation does not prepare the same revision again.
  - Personal mode wires no planner and no effect adapter yet. Before one is wired, bind
    `repair.calendar_id` to the calendars of the connection the effect is sent on.
  - A lost approval-request notice after a proposal is not retried; the proposal expires safely.
  - `ModelAPIError` (the local model is down) is terminal for that revision, and so is a graceful
    shutdown in the middle of a call.
  - There is no hourly cap on prepared and approval notices.
  - The embedding and index pass does not take the model lock.
  - A crash between the specialist's completed write and the `runs` row leaves no run record.
  - A stored answer whose claim was later invalidated (the context moved before its notice) counts
    as a stale attempt and is prepared again, under the three-attempt cap. A crash-time claim is told
    apart only by having no preparation buffer, so a crash in the instant between the buffer and the
    published answer would also be retried once.
  - An obligation the builder cannot serve (no window, paused source) is looked at again every
    five minutes, not on every tick.

## Guided setup: `john onboard` (D3.18)

`john onboard [section] [--non-interactive]` (module `pa.ops.onboard`) is the guided, resumable path
from a fresh clone to a paired Telegram bot. Offline tests (fake Bot API, in-memory keyring,
scripted console) prove it; it has not been run against Telegram.

- **Sections**, each with a done-check that reads real state and an idempotent `run`: `settings`
  (`.env`), `doctor` (the environment and storage checks), `instance` (`john setup`), `telegram`
  (token, webhook, pairing, connection, setup message) and `next` (the summary, which always
  runs). `john onboard` skips the sections already done; `john onboard telegram` runs one, and its
  inner steps each report "already done" or do their part. Later sections (Google, WhatsApp, the
  model) register through `register_section`; the command line and `onboarding_status` pick them up.
- **Console seam.** All prompting and printing goes through the `Console` protocol (`say`, `ask`,
  `ask_secret`, `confirm`, `step`, `countdown`); `PlainConsole` is `print`, `input` and `getpass`.
  A front end supplies its own. `--non-interactive` never prompts: it stops with `Next: <command>`.
- **`onboarding_status(settings)`** returns each section's name, done or missing, a detail and the
  one next action, from the keyring, the files and the database only: no prompt, no network. It does
  not know whether the stored token is still valid; `john telegram status` asks Telegram.
- **`.env`.** Written with exclusive creation (`open(..., "xb")`), UTF-8, no BOM, LF, only `PA_MODE`
  and `PA_RUN_OWNER`. An existing file is shown by key name (values only for those two) and never
  touched; a key whose name looks like a secret is flagged. Both settings loaders read with
  `utf-8-sig`, so a file written by PowerShell's `utf8` (which adds a BOM) works.
- **Token.** Only `Console.ask_secret`, then `getMe`. A 401 is "revoked or mistyped", asked again up
  to three times; a network failure is not blamed on the token. Stored in the keyring, never in
  output, logs, exceptions or files (a test scans everything under `tmp_path`).
- **Webhook.** `getUpdates` with no offset and `timeout=0` (nothing is confirmed) detects a
  conflict, then `deleteWebhook` always runs. `getWebhookInfo` is not an allowed method, so a set
  webhook is inferred from the 409. A 409 that survives the delete means another program polls the
  bot.
- **Pairing.** `PairingSession` unchanged except that `/start <code>` (the deep link
  `https://t.me/<bot>?start=<code>`) is judged exactly like `/pair <code>`: one use, five minutes,
  five attempts, private chat only, `is_bot` false, no forward, no edit. A bare `/start` (the bot
  opened by hand) pairs nothing and costs no attempt. The 8-character code (A-Z and 2-9) fits the
  start-parameter alphabet. The binding is the numeric Telegram user ID of the sender, never a
  username. Whoever sends the correct code from their own private chat is the owner: the code is
  shown only on the terminal. Each refusal prints a plain-language hint; the countdown comes from
  `pair_owner`'s `on_wait` and `on_outcome` hooks.
- **Setup message.** One `notify_owner` action, "Setup complete; try /status", proposed with the
  intent key `onboard:setup:<connection>:<chat>`, dispatched through the `Outbox` and receipted
  like any notice. A rerun finds it `confirmed` and sends nothing. An `unknown` outcome is reported
  and never retried.
- **`john telegram status [--db]`** now asks the bot (`getMe`), checks for a webhook conflict, reads
  the pairing, the connection row and the setup message, and prints exactly one `next:` line for
  the first missing piece (`john onboard telegram`, `john onboard instance`, or
  `john run` when nothing is missing). While `john run` holds the lock it does not poll.
- **Console contract for a richer front end (D11.2).** `Console.say(text, *, kind=...)` carries a
  kind (`text`, `hint`, `link`, `command`, `warn`; `SayKind`); `PlainConsole` ignores it. Steps use
  `StepState.ALREADY` (done before) and `StepState.TODO` (left for later) instead of text prefixes
  inside `SKIPPED`; `PlainConsole` adds the words "already done: " and "to do: " itself. Each doctor
  check is a step `doctor: <name>` (`DONE`, `FAILED`; a warning is `DONE` with "warning: " in the
  detail). Step names are `<section>` or `<section>: <step>`. The pinned question list is
  unchanged.
- **`earlier_next_action(settings)`** (also `onboarding_status(..., sections=...)`) gives the next
  action of the first of `settings` and `instance` that is not done; `john telegram status` prints it
  as `next:` before its own pieces. `john onboard` with no terminal on standard input runs as
  `--non-interactive`.
- **Hermes reuse.** Ideas adapted from `NousResearch/hermes-agent@5938f04` (MIT) are listed in
  `docs/upstream-reuse.md` and `THIRD_PARTY_NOTICES.md`; nothing is vendored.
- **Pairing ignores older updates.** `pair_owner` confirms but never offers an update dated more
  than 30 seconds before the pairing session started, so Telegram's retained updates and strangers'
  earlier messages cannot use the five attempts. The `.env` change preview shows only the added
  lines (no neighbouring lines), `.env` keys match without regard to case and accept `export `, and
  in demo mode the Telegram section states that it uses a real bot.

## Admission, bursts, truncation tripwire and index integrity (D4.14a)

- **A burst becomes consecutive windows.** Admission asks the question triage asks
  (`window_fits_triage`, in `ingest/triage_fit.py`) before adding an event. If the window plus the
  new event would not fit one triage prompt (worst-case labels, repair instruction included, no
  lead-in), the window closes with reason `max_bytes` and the event opens the next one. Each window
  has its own job and run, so each is triaged once and a re-run asks nothing. The earlier window is
  the next one's lead-in and is dropped first when room is short. Twenty messages of 140 bytes
  now become two windows instead of one window that was refused and never read.
- **One message too large alone** is isolated in its own window. It used to fail with category
  `budget_exhausted` (stage `context`) without a model call; since `fit-v2` it is read as an
  excerpt (see "Oversized windows are rebuilt to fit" below).
- **Windows closed before this change** that are over budget are not re-split; `fit-v2` reads them
  in part instead of refusing them.
- **Truncation tripwire.** After every call on the local model, whatever the role, the reported
  usage is checked as defence in depth behind the byte guard (a token covers at least one byte): at
  most 6,144 prompt tokens, at most 8,192 with the output, and not at the silent-cut count (about
  4,098, what a misconfigured `num_ctx` 4096 would leave) while our estimate was larger. Otherwise
  the call fails with category `verifier_failed` and its content is never used (triage ends the job
  `failed`; the episode keeps the charged call). A missing or zero prompt count is *unverified*, not
  refused: Ollama reports only newly evaluated tokens, so a prompt-cache hit (a repair, a repeated
  prompt) can report a small or zero count. That reply is accepted and counted by
  `request_guard.usage_unverified_count()` (health counter `usage_unverified`; surfacing it in the
  health lines belongs to `ops/runtime.py`, not done here). Offline test models are not judged.

- **`john doctor` checks the lexical indexes.** For `evidence_fts`, `retrieval_chunks_fts` and (when
  the table exists) `conversation_turns_fts` it runs FTS5 `integrity-check` against the content
  table. A drifted index is a `fail` row naming `john doctor --fix`. `john doctor --fix` rebuilds that
  index from its content table under the instance lock, so it is refused while `john run` is running
  and changes nothing in the canonical tables. A database that does not exist yet is skipped.

## Oversized windows are rebuilt to fit (D3.x, `fit-v2`)

A first read of long real mail showed that a window over the 6,144-token input limit used to fail
on its first attempt with no model call and was never retried, so long messages were never
triaged. `fit_context` (in `ingest/triage.py`) now rebuilds the request before it refuses it. Each
step runs only if the one before did not fit, and the request is counted with the same byte meter
as before; nothing is ever sent over the limit.

1. Drop the lead-in (the previous window), oldest message first (unchanged).
2. Show each long new message as its first 4,000, 2,000, 1,000, then 500 characters (the first cap
   at which the whole request fits). The excerpt is a prefix of the stored text, cut on a
   character boundary (never inside a surrogate pair, between an emoji and its joiner or modifier,
   or between a letter and its combining mark).
3. Still too long: keep the newest messages that fit at 500 characters and leave the older ones
   out. As a last resort the one newest message goes down to 250 or 100 characters.
4. Only if nothing fits is the job a `budget_exhausted` failure, with stage `context:fit-v2`.

What the model is told. Code appends ` [… N more characters not shown]` to a cut message (outside
the message text; a sender typing that marker has its bracket defused) and, only when something
was cut, adds a `NOTE (written by the system)` line after the messages: a cut message does not end
there, and N older new messages are not shown. A window that fits renders exactly as before, so
`triage-v1.3` and the cached answers are unchanged.

Evidence. Quotes are looked up in the shown text only, and whole-message evidence ends at the
excerpt, so an obligation or fact never cites words the model did not read.

Coverage on the run. A cut window is a completed run, not a failure. Its `failure_stage` reads
`fit-v2:cut=<messages shortened>,left_out=<messages not shown>` (joined with `;` to
`quotes_dropped:...` when both apply). The activity log gets `triage read_in_part n=<left out>` and
`triage cut_messages n=<shortened>`, counts only. The stage deliberately does not start with the
digest's `partial:` prefix: the digest skips any window with a `partial:` completed run, and a cut
triage must not stop that window being digested.

One more try for the old failures. When the triage worker first runs after the upgrade it puts
back to pending every failed `triage_window` job whose newest run is exactly the old refusal
(budget failure, no model call, stage `context`, message `triage context exceeds input budget`).
The retry records a newer run, so the job can never be selected again; a failure under `fit-v2`
carries stage `context:fit-v2`. Jobs that failed for any other reason are not touched. The
activity log line is `job requeued_fit n=<jobs>`.

A triage job whose process stopped while it held the lease needs nothing from this: after the
lease (3 minutes) expires, `lease_next` hands it out again. If the process died after the model
call was charged but before the answer was stored, recovery asks once more: triage is a read-only
call with atomic publication, so it has no external effect. The lost call is charged its full
per-call timeout (60 s) of active time, saved with the next reservation; if the episode (8 calls,
120 s, 2 repairs) still has room the window is prompted again and the completed run's stage carries
`recovered_after_lost_call`. A second lost call meets the same charge and the budget stops it: the
job ends as a `budget_exhausted` failure at stage `recovery` whose message says an earlier call was
lost and nothing is left to ask again. The earlier rule failed such windows for good with the
message `prior triage attempt has no reusable completed result; recovery stopped`; when the worker
starts it puts those jobs (no recorded call, stage `recovery`, that exact message) back to pending
once (`job requeued_recovery n=<jobs>`). The new message differs, so no job is selected twice.
The `finished`, `failed`, `read_in_part` and `cut_messages` lines are written as each triage job
ends, not after the whole backlog, so a stop in the middle of a long drain no longer loses them.

Not done on purpose: Gmail stores the plain-text part (or the HTML reduced to text) with the
quoted history kept, up to 64 KiB, and triage does not strip it. A structural clean-up (quoted
`>` lines, whitespace runs) would break the "excerpt is a prefix of the stored text" rule that
keeps evidence offsets valid, so it is left for a later decision.

## The dense lane in preparation, and retrieval quality (D4.13)

- **The switch.** With `PA_RETRIEVAL_PROFILE=hybrid` (the supervisor carries the configured
  profile to the prepare task; an index under the lexical setting is unused), `john run` builds one `ChunkIndex` with its
  `DenseIndex` (as before, for the index pass) and gives the same object to the prepare task:
  `NextStepService(retrieval_profile=hybrid, chunks=...)` selects the specialist's history
  through the fused search. `lexical` (the default) builds nothing and changes no request byte.
  A hybrid service without a dense lane is refused when it is built, not at the first run.
  The query embedding runs in a worker thread, off the event loop, under the 5 s query timeout.
- **What the specialist reads.** Under `hybrid` the pinned `current_context` payload always
  carries `history_status` (`complete`, `incomplete`, `stale` or `none`), `truncated` and
  `degraded` (the embedder was down or the index not caught up, so the lexical lane answered).
  Under `lexical` they appear only when the payload fitter itself had to drop something to fit
  the read bound; any other lexical run, including one whose excerpt was clipped at 512
  characters, keeps exactly the payload it had.
  A hybrid publication records `retrieval hybrid` (and `retrieval degraded: <reasons>`) in
  `result.constraints`; a lexical one records nothing. The evaluation runner's `RunBatch` names
  the profile (`retrieval_profile`, `lexical` today) so B0 to B3 are compared under one frozen
  configuration.
- **A payload that does not fit.** The 3,072-byte read bound no longer fails the preparation:
  history hits are dropped last first, then fact slots, never the trigger, and `truncated` is
  true. The builder's own 6,144-byte budget on the selection JSON (about 520 bytes of metadata per
  excerpt) is stricter than this bound for realistic text, so the payload cut is a backstop.
  **Cut order of the builder (`ContextBuilder._fit`, D6.8).** Unused candidate IDs first; then
  history, newest first, but **evidence the request named by ID** (`history_exact_ids`: the
  specialist's own staged search and read) is skipped while any other history remains; then fact
  slots, last first; the pinned history only as a last resort. Before D6.8 the pinned research was
  the newest history and was cut first, which made a preparation fail as "browser read is outside
  admitted context" as soon as the owner's three preference slots joined the selection. With no
  pin the order is unchanged (`tests/unit/test_context_fit.py` pins both orders).
- **History query.** `pa.agents.handoff.history_query`: up to eight distinct keywords (four from
  the verbatim quotes the obligation cites, re-read from the stored body and validated against
  the event; two from the names of the entities its facts are about; the rest from the title),
  then the whole title for the dense lane, cut to 256 characters. The obligation's cited events
  on the same connection (other than the trigger) are passed as exact IDs. An erased or retracted
  citation contributes neither a word nor an ID.
- **Lexical candidates.** The chunk index's lexical lane no longer keeps "the newest 512 chunks
  matching any word" before BM25. Candidates are the chunks holding every query word that occurs
  in the scope, then each remaining word's newest matches, rarest first with an equal share of
  the free slots. The scope SQL and the owner-scoped BM25 are unchanged. Portuguese and English
  stop words (`pa.memory.stopwords`, from OpenClaw, MIT; no one-letter words) are dropped from
  lexical queries over the owner's messages only: workflow, reference and observation searches
  keep every word ("site a" and "site b" differ by a letter). A query of only stop words keeps
  them. The legacy whole-message lexical profile tries all words
  (AND) first and, if no message has them all, falls back to the rarest-first per-word candidates
  (OR); it also searches the first eight content words of a longer question instead of refusing it
  (`invalid_input`), which used to fail a preparation for an obligation with a long title. The
  plain chunk `search` (workflow memory) still refuses more than eight raw words.
- **Indexing.** The catch-up (`index_missing_personal`) walks by position past events that
  yield no chunk (blank bodies), so 256 of them cannot hide later messages. The embedding backfill
  continues its scan after the last chunk taken and reads the primary key in order, instead of
  re-scanning every chunk for every batch of 50.
- **Not done here** (audit items 5 to 15): the dense lane still scans only the newest 8,192
  vectors (about 2.6 s per query at 50,000 messages); source time in retrieval; calibrated token
  admission; FTS integrity in `john doctor`; the scale evaluation.

## Retrieval at scale, neighbours and scan flags (D4.14b, phase 1)

- **Dense lane.** Every query runs the scope SQL (owner, corpus, connection, retention,
  retraction, generation, cutoff and `since`) and reads IDs and content hashes only. The vectors of
  those chunks come from an in-process cache on the dense index (`DenseIndex.vectors`, one entry
  per owner, one generation, at most 100,000 vectors and at most `cache_bytes` of them, default
  256 MB, about 87,000 vectors at 768 dimensions; the matrix never grows past either limit; compacting after an erase briefly holds the old and the
  new matrix, so the peak is about twice the byte cap). A
  vector is loaded from the database the first time its chunk is scored and reused while the
  chunk's text hash is unchanged; every query compares a token of the generation's stored vectors
  (count, and the sum and maximum of their chunks' positions), and when it changed the vectors
  whose rows are gone leave the cache (an erase followed by an add moves the positions, so the
  erased vector does not stay resident). The cache decides no scope: a chunk the SQL did not admit is not
  scored, so erasure, retraction and the time range apply at once. If the scope holds more than
  100,000 chunks the newest are scored and the result says `dense_scan_capped`. Cosines are
  rounded to six decimals before ordering, so a last-bit difference never reorders equal chunks.
  The cutoff, and `since` for a search of messages only, are plain comparisons on
  `retrieval_chunks.created_at` (a personal chunk's `created_at` is its event's `observed_at`), so
  the `(owner, corpus, created_at)` index answers them as a range.
- **Neighbours of chat hits.** `retrieval.chat_neighbours` returns up to two eligible messages
  before and after each of the top three chat hits (by arrival position in the same chat, within
  400 positions), as excerpts of at most 240 characters inside the excerpt budget the hits left,
  nearest first, each labelled with its offset and the hit it sits next to. They pass the same
  scope as hits; an erased, retracted or out-of-scope message is skipped without taking a place.
  `HybridEvidenceRetriever.search_with_provenance(..., neighbours=True)` adds them; no consumer
  uses them yet (Ask John, D4.14b phase 2).
- **Scan flags.** The ingestion scan is at pattern version 2 (Hermes threat shapes, flags only).
  `pa.memory.flags` reads a source's flags from its canonical body now, so a widened list applies
  to old messages. The flags are advice (ordinary business mail matches them) and a preparation is
  never refused for them. The specialist payload carries `flags` on a flagged source; each body is
  scanned once per preparation, off the event loop. When every source a preparation rests on is
  strongly flagged (`instruction_pattern`, `role_hijack`, `leak_system_prompt`,
  `html_comment_injection`, `hidden_div`, `send_to_url`, `context_exfil`) the owner's `prepared`
  notice adds one fixed line ("The source looks like it contains instructions; check it before
  acting."). A candidate fact is skipped only when a strong match overlaps its label span (a
  flagged sentence elsewhere in the message does not stop it); each skip is counted
  (`FactPublishingLinker.skipped_flagged`) and logged without text, and the obligation is still
  created. The owner's own commands and chat messages with John are never flagged. Weak flags
  (invisible characters such as an emoji's variation selector, mixed script,
  bidi marks, long lines) are shown and decide nothing.

## Old messages and tasks (D3.x)

The first mailbox read brings up to 90 days of history, so triage compares dates before it makes
a task. Only dates and types decide; no wording is ever checked.

- **A date already over makes no task.** If the due the quote resolves to has fully ended when the
  worker reads the message, nothing is linked and the run stage says `skipped:stale_past_due`. A
  day ends at midnight after it in Brussels (DST included; a day window's end day is exclusive).
  An event at a set time lasts until the end of its day; a deadline at a set time ends then. This holds however fresh the message is: the owner asked for no
  outdated tasks (9 Nov), and a meeting that a backlog held until after it happened is over too.
- **Old mail with no date makes no task.** A message's age is how old it already was when John
  first saw it (its own time against the time it was observed), never the time the worker gets to
  it; the newest of the messages the task would cite sets it. A window with no date whose source
  was older than
  `PA_TRIAGE_UNDATED_MAX_AGE_DAYS` (14; 1 to 3650) when first seen is skipped as
  `skipped:stale_old_undated`.
- A cancellation is never skipped, and a future date from old mail still creates a task. The
  window completes normally and is not asked again.
- **Suggestions tidy themselves.** The prune pass (every `PA_RUN_PRUNE_INTERVAL_H`) cancels
  proposals nobody answered: a dated one more than 1 day after the latest of its date's end, its
  creation and its last change; an undated one 30 days after its last change. At most 50 per pass,
  reason `expired_unanswered`, reminders cancelled (`area=tasks code=expired n=<count>`, and
  `Closed N unanswered suggestions` in the status). A task the owner wrote, accepted, edited,
  snoozed or approved is never touched by the worker.
- **One-time tidy at start.** `john run` cancels tasks that earlier versions made from old
  messages and would now be skipped (reason `stale_on_arrival`; triage-made, still at revision 1,
  proposed or active, never one the owner engaged with), at most 300 per start. A marker file
  `<database>.tidy_stale_on_arrival_v2` is written after a pass that finished without a fault or
  the limit; with it present later starts do nothing. `john status` and `/status` show
  `Tidied N outdated tasks from old messages` for that run (`area=tasks code=tidied_old n=<count>`).
- A later live message with the same key brings back a task the sweep or the tidy closed (it
  reopens); one the owner dismissed stays dismissed.
- A task cancelled before its new-task notice went out gets no notice.

## Typed memory as a retrieval source, and the message's own time (D4.14b, phase 2)

- **Migration 026.** `retrieval_chunks` is rebuilt (SQLite cannot widen a CHECK): the `memory` corpus
  joins the four others, `source_at` is added with a partial index `(owner, corpus, source_at)`, and
  `source_events` gets `(owner, connection, resource, seq)` for the chat-neighbour lookup. Chunks,
  positions and vectors survive (the migration sets the vectors aside, because the rebuild would
  cascade-delete them, and puts them back; the position counter does not go back). Take a backup
  first, as for every schema change; on a large index the copy takes a moment.
- **What is indexed.** `MemoryIndex.sync(ctx)` writes one entry per current fact (source or owner
  authority, support still retained and unretracted; an unconfirmed candidate is not indexed), per
  obligation (not a redacted one) and per owner-profile line: the words that help find the record
  (entity name, predicate words, value text, an obligation's kind and title), named by identity
  (`fact:<id>`, `obligation:<id>`). Newest 3,000 facts and 1,500 obligations. John's replies and
  conversation turns are never indexed. It is idempotent: an unchanged record keeps its rows and
  vectors; a record that is no longer current is deleted (`complete` sync).
- **What is served.** `MemoryIndex.search` returns identities from the index and then re-reads each
  record: a fact must be `supported` for `valid_at` through `FactService.query` scoped to the given
  connections (so an erased, superseded, retracted, out-of-scope or not-yet-valid value is never
  served, whatever the index still holds), an owner-profile line must still be quotable from a
  supporting source, an obligation must have its title and at least one retained source. A hit that
  fails takes no place. The index is derived data: triggers (migration 026) delete the entry the
  moment its fact is erased, superseded or loses a source to a retraction, or its obligation title is
  redacted, and a forgotten connection reaches the same triggers through the existing erasure.
- **Typed evidence for Ask.** `agents/ask_memory.py` (`AskRetrieval`) turns hits into the items
  `AskService` renders: `fact:<id>`, `obligation:<id>` (the same task line as today) and
  `profile:<section>` (a statement, "you told me"). `message_items` searches the owner's messages by
  the hybrid search, restricted to the day range the question named, with up to two labelled
  neighbours per top hit (also inside the range), the ingestion-scan flags on message and neighbour
  lines (fact, obligation and profile lines carry none: they are records, not source text), and the
  trigger left out. `resolve_past_days` reads "last Tuesday", "terça passada", "last week",
  "anteontem" in Europe/Brussels; "last Tuesday" asked in the same calendar week covers both
  readings and carries the reason `last_weekday_ambiguous` (`temporal_resolve` refuses past days: it
  serves deadlines).
- **Races and scope (security review).** `index_memory` re-reads, inside the writer's own
  transaction, whether each record is still alive: a fact erased, superseded or whose support was
  retracted, an obligation whose title was redacted is not written, and any such chunk an earlier
  racing write left behind is swept out (the full-text copy and vectors go with it, and the WAL is
  checkpointed when anything was removed). An obligation hit must have a source on one of the
  asked-for connections. An owner-profile line is served only for owner authority, about the owner
  (when the index knows the owner's entity) and resting on the owner's own chat messages. The
  backfill selects only anchors inside 1970 to 2200, so absurd ones cannot starve it;
  `resolve_past_days` answers only for sent times in 1971 to 2199. A candidate fact's label is
  checked for instruction-like text in a 4,096-character window either side of it, and a source's
  flags are read from its first 64 KB, so a hostile body cannot hold the writer or a worker for
  seconds.
- **Trigger text steers which owner facts the specialist sees (known, accepted).** The question
  the builder searches with (`history_query`) comes from the preparation's trigger, which is text
  written by other people, so a message can nudge which of the owner's facts are added as slots. No
  code fix exists, because choosing by the text is what retrieval is. It is acceptable because
  every slot passes the same owner, scope, validity and support checks as any other, the specialist
  is read-only, and any effect it proposes still needs the owner's exact approval; a nudged slot can
  at worst put a true fact of the owner's in front of a read-only step. The backfill's work list
  (personal chunks with no message time) has its own partial index, so a pass costs what is left.
- **Message time.** A personal chunk's `source_at` is its message's anchor instant (a date-only
  anchor: the local midnight of that day; no usable anchor: none, so the message is outside every
  range). `ChunkQuery.source_from` and `source_until` are a half-open range on it, and
  `HybridEvidenceRetriever.search_with_provenance(..., source_range=...)` passes one. After a backfill
  every old message shares one `observed_at`; only `source_at` tells them apart. Chunks written
  before the migration are filled by `ChunkIndex.backfill_source_at`, which `index_missing_personal`
  runs on every pass (time column only: no re-chunking, no lost vector).
- **Specialist.** `ContextBuilder(..., memory=MemoryIndex(...))` adds, after the request's own fact
  slots, the slots the question points at (at most eight slots in all), read through the same
  `FactService` query and support checks. `NextStepService` passes it for the hybrid profile; until
  the index step calls `sync`, nothing is added.
- **Wired (D4.14c).**
  - **Ask John AI.** `AskService` takes an `AskRetrieval` when the hybrid profile is on (`app.py`
    builds it from the shared index; the lexical profile keeps the exact reads it always had).
    For a question that names no calendar or task route, `_evidence` adds typed memory
    (`memory_items`, falling back to the slot-name match while the memory index is still empty)
    and messages (`message_items`, with neighbours, flags and the day range).
  - **Day range.** The range is the question's day when that day has begun (a message cannot have
    been sent in the future, so "next Friday" is a day a message talks about, not one it was sent
    on), or the past day `resolve_past_days` reads ("last Tuesday"); a reader that fails means no
    day. If nothing was sent in the range the search is repeated without it and the prompt says
    "No message was sent <days>; the closest matches follow."
  - **Prompt budget.** The whole prompt is still counted before the call, so an over-budget
    request is refused without one.
  - **One compose path.** `pa.ops.ask_compose.answer_question` reads the conversation context
    and calls the service; the supervisor's ask step and the `john` session both call it, so the
    terminal and Telegram answers use the same memory retrieval. The question's own event is
    passed as `exclude_events`.
  - **Message lines.** A message line now reads `sent <time it gives for itself>` (its anchor);
    `received <ingestion time>` only when the anchor has no usable instant. This includes the
    lexical profile's route (an intended change: the same words on every route).
  - **Citations (review B1).** A profile line is cited by the head fact that states it
    (`fact:<id>`), never by its section: the profile is one fact per section, replaced by each new
    statement, and a section citation stayed alive while an older version existed. Every memory
    item also carries the source events it rests on, and the stored reply cites those too
    (`AskReply.stored_refs`), so the scrub triggers of migration 025 (erasure of the event or the
    fact, retraction of the event, redaction of the obligation) clear the stored reply and the
    queued copy. `ConversationLog.live_cited` accepts a `fact:` only while it is an asserted,
    un-erased head (not the target of a supersession). A model-written `profile:` reference is
    still refused like the other typed references. `/why` accepts obligation IDs only.
  - **Absence and thin days (review S2).** "No message was sent <days>" appears only when the search
    ran to a complete index status; an incomplete index, a stale revision or an error says "None
    found among messages sent <days>". For a window that contains the moment of the question
    ("today", "this week") with fewer than half the message slots filled, the rest are the best
    hits from before the window, each labelled "sent before <window>".
  - **Flags** now also appear on fact, obligation and profile lines, taken from the events they
    rest on (owner-authored events are never flagged).
  - **Index step.** `Supervisor._index_pass` keeps the memory index in step
    (`MemoryIndex.sync`) after the chunking, only when the owner's context epoch moved since the
    last sync, with the owner's own entity so the profile subject check holds; a failure is logged
    (category only) and tried again, never raised. `NextStepService` gets the owner entity too.

## MCP servers the owner adds (D11.7e, AD-29, migration 033)

- Only the owner adds a server, only from a terminal: `john mcp add <name> [--env N=V]
  [--secret-env N] -- <program> [arguments]`. It shows the program, its arguments and its folder,
  asks for secrets at a hidden prompt (they go to the Windows Credential Manager under
  `mcp/<name>/<NAME>` and nowhere else), and starts the program once only after a yes (default
  No). There is no `--yes`.
- A shell, inline code (`-c`, `-e`, `--eval`, `-Command`) or a `.bat`, `.cmd` or `.ps1` target is
  refused; `npx`, `uvx`, `bunx` and `pipx run` without an exact version ask a second time.
- The program and the first script file in its arguments are pinned by SHA-256. A different file
  makes the server `changed`: nothing starts until `john mcp review <server>`, and `john doctor`
  warns (`MCP servers`).
- Every tool is off after `add`. `john mcp enable <server> <tool>` shows the program's own
  description, what John AI would fill in, and asks for the owner's "use it for" words. A tool the
  read gate refuses (action in the name, a writing hint, an address or recipient input, nested or
  large input, a descriptor over 8 KB) cannot be turned on. A tool whose description changes is
  `changed` and off until reviewed.
- `john mcp try <server> <tool> name=value` calls a tool and shows the answer quoted; nothing is
  stored or logged. `john mcp off <server>` / `on` stop and resume a server; `/mcp disable <server>
  <tool>` and `/mcp off <server>` work from Telegram, the other verbs are shell-only.
- `john mcp forget <server>` removes the rows, the keyring secrets, the folder
  `<data dir>\mcp\<name>\` (only a direct child of `<data dir>\mcp\`; a link is unlinked, not
  followed) and any stored reply that quoted one of its calls. It cannot erase what the program
  kept on its own.
- Limits: start 10 s, `tools/list` 10 s, a call 20 s, one server at a time (a file lock in its
  folder, 5 s wait), 30 calls an hour, 64 KB read and 16 KB kept. stderr is only counted.
- Not in this phase: MCP tools in the chat agent's list (D11.7f). Not verified: Windows (the
  job object that ends the process tree, a window-less child, `CREATE_NO_WINDOW`), a real MCP
  server other than the test server.

## Ask John AI: free-text questions in the control chat (D4.11; the answer path is D4.17b)

- **Who is asked.** Plain words from the paired owner in the private control chat. Slash commands
  are unchanged; forwarded, quoted, edited, third-party and group messages are never processed;
  `/new`, `/forget chat` and `/forget chat confirm` are exact lines. A message that starts with
  a slash after a space or an invisible character is a malformed command ("I did not understand
  that"), not a question.
- **Two halves.** The inbound loop (the poller's thread) only submits: it stores the question
  (`ConversationLog.record_owner_message`, idempotent; a redelivered question is neither stored
  nor answered twice), sends one `sendChatAction` `typing` and returns. Since D4.17c there is no
  small-talk table, approval hint or language detector in front of it: a greeting, a thanks or
  "approve that" is a question like any other, and the chat agent answers it. The only text
  code writes without the model is a fixed line for a structural refusal (too long, over the
  hourly cap, a stale question, a failed turn; `channel/fallback_text.py`, English and
  Portuguese). The supervisor's ask step finds stored questions without a reply (`unanswered`, at
  most ten minutes old: a longer outage gives no late answer) and answers the oldest one through
  the chat agent (`ops/ask_compose.answer_chat`). The poller step wakes it after every batch of
  updates; otherwise it looks every 30 s.
- **One GPU job at a time.** The ask step takes `Supervisor.model_lock`, like triage and
  preparation. A question never runs beside them. Triage and preparation wait (re-checking every
  half second, at most 20 s per pass) while a fresh question is unanswered, so a question is
  served before the next background job starts. A job already holding the lock is not
  interrupted: a long triage drain or a 120 s preparation still delays an answer (known; the
  drain would need a per-job yield in `process_triage_jobs`).
- **One episode per question**: at most 8 model calls and 120 s. What the owner says about
  themself is kept by the model through the `memory` tool (notes and profile lines, with history
  and size caps); there is no extraction call and no first-person or question-word check.
- **Staleness and the day.** A question the transport says was sent more than ten minutes
  before the bot saw it gets one fixed line ("I could not answer this in time ... ask again"), is
  not stored and is not answered; otherwise the turn is dated by the transport's send time
  (clamped to now), and "today" is read against that day, not the processing day. The ask step
  also drops a stored question older than ten minutes silently.
- **What John AI may write.** The model writes the reply; code checks structure only. A fact it
  cites is an alias (`E1`, `T2`, `N3`) of an item the context pack or a tool showed it, and code
  writes the reference lines under the reply. A reply that names an alias it was not given is
  refused. There are no time, link or wording checks on the reply (AD-30 section 2): what makes
  untrusted text safe is that it is fenced and quoted as data, that a turn which read it cannot
  change anything without a code-issued confirmation, and that every effect is a typed proposal.
- **Reply path.** The reply is stored (`record_reply`, with what it cited) before it is sent, then
  sent through the `notify_owner` effects path with the intent key of the question's transport
  message, so a retry or restart never sends it twice. A provably unsent answer is retried
  twice, after 30 s and again later; an unknown outcome is never resent. Once a send is
  confirmed or unknown the action drops its payload and preview (outbox, like the approval
  request); only the hash stays, so a replayed proposal finds the row and sends nothing. If a
  source the answer cites is erased while the model works, the stored reply becomes the
  placeholder and nothing is sent. A budget, model-unavailable or unreliable outcome has a fixed
  reply and is stored like any other, so the question is not asked again after a restart.
- **Typing.** `sendChatAction` is the fifth Bot API method, with `{chat_id, action: "typing"}`
  only and only to the paired chat. The supervisor repeats it every four seconds while a question
  waits for the model. A failure is ignored and never retried; after three refused answers in a
  row (token rejected, bot blocked) typing stops until the next start.
- **Erasure.** `/forget chat confirm` erases every stored owner chat message through the ordinary
  erasure path; the turns, the profile facts and the profile page go with them. When a source a
  reply cited (a message from any connector, a calendar event, an obligation or a fact) is
  erased or retracted, that reply's text is replaced by a placeholder (migration 025 triggers);
  the question still counts as answered. The answer's `notify_owner` action holds no text once
  sent; one that is still unsent (`known_not_sent`, after a failed send) is cancelled and
  redacted by the same triggers and by `/forget chat confirm`, which also checkpoints the WAL.
  Other notices (`owner_reply`, reminders) are unchanged and keep their text.
- **Logs** carry categories, counts and timings only; never a question, an answer or a title
  (`test_no_question_answer_or_title_text_appears_in_the_logs` plants marker words and checks).
- **Limits.** The hourly question cap is in memory (a restart starts a new window). With the
  hybrid retrieval profile the query embedding runs inside the turn and can block the event
  loop for up to `PA_EMBED_QUERY_TIMEOUT_S`. Conversation turns are matched lexically only.
  `/stop` (cancel a running question) is not built. Known and recorded in the traceability
  map: a retraction does not redact a reply that cites only an obligation; the FTS statistics of
  the turn index are shared; "received" is ingestion time for the events; the typing action is
  sent inline in the poller thread, the delivery attempt counter is in memory, and a stale
  question is dropped silently; `plan_json` does not record the model version; the owner CLI
  needs its own connection for `OwnerProfile`.

## The John AI command line (D11.2)

`john` is one entry (`pa.app:main`). `john` alone opens the session; every other verb is a `john` verb of
the same name. (The older program name still starts the same entry, for developers; no screen shows it.)

- **One command service.** The session and `john <verb>` run a line through `LocalOwnerChannel`
  (`pa.cli.local_channel`): the strict `OwnerRouter` grammar with `TrustedChannel.CLI`, then what
  the Telegram loop hands the same result to: `OwnerCommandHandler` (commands, `/accept`,
  `/dismiss`), the fixed help text (`/help`, `/start`, greetings), `ConversationCommands` (`/new`,
  `/forget chat [confirm]`) and the ask path (free text). The owner is `PA_RUN_OWNER` on this
  data directory, never the text. `tests/integration/test_command_parity.py` lists the commands from
  the router's own grammar tables and fails when `john` cannot reach one (no verb in
  `pa.cli.program.OWNER_COMMAND_VERBS`, no session command, no sample), so a slice that adds a
  command to the router adds it to the CLI in the same change.
- **Free text** takes the same path as `john run`: `pa.cli.ask.CliAsk` stores the question on
  the control connection, runs the chat agent through the one compose path (`answer_chat`; the
  agent is built from `ChatParts` by `pa.app.cli_ask_deps`, from the same `_runtime_parts`
  wiring), stores the reply with what it cited and applies the hourly cap. There is no
  small-talk table and no plain-action step: the model decides, code checks structure. A change
  the agent asks the owner to confirm is put to them as a `y/N` prompt after the reply
  (`CliAsk.confirm_pending`, `CliConfirmations`). It needs a Telegram pairing (the conversation
  memory lives on the bot's control connection, which is the only connection `OwnerProfile`
  accepts); without one a question gets the help text.
- **Store first, settle always.** The question is stored before the agent runs, because the turn
  needs its ID, session and event before the first tool call. Any failure after that gives the
  question the fixed "unreliable" reply (`CliAsk._settle_chat`), so nothing stays unanswered.
  `john run` also ignores the terminal chat (`CLI_CHAT_ID`, filtered in
  `ConversationLog.unanswered(exclude_chats=...)` from `Supervisor._fresh_questions`), so it never
  answers or sends a terminal question to Telegram.
- **One process runs the model.** While `john run` holds the instance lock the terminal asks it
  through the app API (H2a) and builds no model; failing, it says so in one typed sentence; two `john` sessions
  share an OS file lock in the data directory (`john-model.instance.lock`), held only around the
  model call, and the second is told to ask again in a moment. The hourly cap counts the owner's
  questions from the stored conversation, so Telegram and terminal questions share it; the
  Telegram poller's own count stays in memory and a restart resets it.
- **Light start.** `--version`, `--help`, `status`, `tasks`, `why` and `inbox` do not import the
  model libraries: `pa.ops.paths` holds the paths, `RUN_ACTIVE_MESSAGE` and `InstanceBusy` the
  entry needs, `pa.cli.lazy_ask` holds the terminal's lazy ask wrapper, and `pa.app` loads the
  runtime on first use (`tests/unit/test_cli_startup.py` checks it in a subprocess).
- **Confirmations.** The same steps in both places: `/forget chat` is explained in the chat and
  erased by the exact `/forget chat confirm` line; in the terminal it asks yes or no, and
  `john forget chat --yes` skips the question. Without a terminal and without `--yes` it refuses
  (exit 1). An effect needs the exact `/approve` line in both. Secrets are typed only at hidden
  local prompts (`john onboard telegram`, `john onboard google`).
- **Activity log.** `john run` writes `logs/john.log` under the data directory through a queue
  (rotating, content-free by construction, token-shaped strings masked as a backstop); the
  supervisor adds start, stop, sync results by source, job results by ID and a stopped Telegram
  channel, and rewrites the status file every two minutes so `john status` can say "last tick". `john
  logs` reads that file and the action, task and job states of the last week; `--json` and
  `--follow` exist; none shows a message, a title or a token.
- **Pairing.** While no owner is bound (or for ten minutes after `john pairing list --replace`) the
  bot answers a private chat once per ten minutes with a fixed text and a six-character code, a
  group with a fixed notice, and records at most three pending requests for an hour in
  `telegram/pending_pairings.json` (owner-only file). It reads three facts of an update, never the
  text, a name or a username, and logs none. `john pairing approve <code>` binds that numeric ID
  in the keyring after a No-by-default question. Without `john run`, `john pairing list` asks
  Telegram itself, and only while unbound or in the replace window, so an owner's own commands are
  never read and confirmed away.
- **Screens without `--db`.** `john status`, `tasks`, `why`, `inbox`, `approve`, `deny` and
  `reissue` draw the designed screens (the session's own); with `--db` or `--owner` they print
  the old plain text, which now also names the real mode. `tasks all`/`--all`, `--json` for
  `tasks`, `why` and `inbox`, and prefixes of an ID work like the session's. `.env` is read from
  the data directory, then the current folder.

## Plain-language actions (D4.12; replaced in D4.17c)

The owner can still tell John AI what to do in the control chat, but no classifier, cue-word gate
or label check sits between the message and the model any more. The loop only stores the message
(like a question, so the same hourly cap and the same redelivery protection apply); the
supervisor's ask step runs the chat agent, whose tools do the work inside the question's episode
(at most 8 model calls and 120 s).

- **What was removed.** The `intent` and `tool_slots` roles, the word lists of `agents/intent.py`,
  the `plain_action` function and `channel/nl_actions.py`. Their jobs are the chat agent's tools:
  `task_create`, `task_update` (accept, dismiss, done, snooze), `memory` (corrections and owner
  notes), `source_set` (pause and resume), the calendar tools and `site_add`.
- **Times and targets are code's.** A tool takes the model's text and code resolves it:
  `temporal_resolve` works from the message's own send time in Europe/Brussels, and a doubtful
  time (3 without am or pm, the repeated hour on 25 October 2026, a time already past) is refused
  with a typed reason the model then asks about. Targets are the owner's own obligations, found by
  an alias or ID the context pack or a tool result gave the model; an ID the model made up is
  refused.
- **Owner-local actions run at once** in an authenticated owner turn that read no third-party
  text, through the commands' own services: a new task is `ObligationService.create_owner_authored`
  (creation key from the transport message ID, so a redelivery adds nothing), accept and dismiss
  are `decide_proposed`, done is `complete_by_owner`. A turn that read third-party text (a search
  hit, an email) needs a code-issued confirmation first (AD-30 5.2).
- **External effects are proposals** (typed `ActionProposal`, exact one-use approval, atomic
  dispatch, read-back receipt). A calendar create, move or delete asked for in an authenticated
  owner turn runs directly; see "The John AI chat agent".
- **Agreeing is not approving.** "yes" and "approve that" are text for the model. The router
  still refuses a bare confirmation as a command; only the exact `/approve` line, a button tap or
  a confirmation code approves.
- **Limits.** A crash between an action and the stored reply repeats the action on the retry; the
  creation key, the compare-and-set and the proposal's intent key make that harmless. `/snooze`
  works as a command and as `task_update`. The accuracy of the real local model on these tools is
  measured on the laptop with `tests/local/test_chat_local.py` and `john probe tools`.


## Chat tools and skills: calendar changes from the chat (D4.15; AD-28; replaced in D4.17c)

The owner asks John AI in plain words to add or move a calendar event, look at a day or list
tasks. Since D4.17c each of these is a **tool of the chat agent** (a typed handler in code,
`agents/chat_tools.py`); the older route (a word gate, an intent call, a slot call and five
shipped skills tied to tools by name) is gone. The model never holds a secret or a permission;
see AD-28 and AD-30.

- **Skills are text.** A skill is a note of how to do something, stored by the owner's chat
  (`skill` tool: view, create, update) or shipped with the program
  (`src/pa/agents/templates/skills/<name>/SKILL.md`, today `flight-search`). A skill never adds a
  tool, a slot or a capability. A shipped skill is read on demand (`skill` view), which loads its
  tools for that turn only (progressive disclosure, see "Flight options in chat").
- **`/skills` lists them.** `/skills` (Telegram), `john skills` and the session's `/skills` print
  the shipped and the stored skills with their state, read-only (`skills/listing.py`). There is
  no `/skills enable` or `/skills disable`: a text skill needs no consent, and an effect skill
  cannot be switched on (see the notes on the skill registry).
- **The calendar tools** keep their old guards: the time is resolved in code from the message's
  own timestamp and zone, the calendar, connection and event IDs come from trusted state, and an
  event with guests needs a code-issued confirmation to delete.

### The calendar writer in `john run`

- In personal mode `john run` registers one `LiveCalendarAdapter` for `calendar_create_event` and
  `calendar_move_event`. It decides again on every call from the owner's own state: the stored
  grant holds a calendar write scope, exactly one **active** Google Calendar connection exists,
  the keyring's account is the one that connection was made for, and the action row belongs to the
  owner. Anything missing means nothing is sent (`known_not_sent`), a lookup finds nothing and a
  read-back is a source failure, never "the event is gone". Fixture mode has no live writer and no
  chat tools.
- "Not offered when calendar writes are not configured" is implemented as *offered but blocked*:
  the skill can be on, but a calendar request without the write consent gets one reply naming
  `john google consent` before any slot call, and nothing is queued.
- **Health.** While changes are off for an owner with a connected calendar, `/status` and `john
  status` show `calendar: changes are off; run john google consent`. `john doctor` has a "calendar
  changes" check: enabled, needs consent (a warning) or skipped when Google was never consented.
- The effect migration is `027_calendar_create_capability.sql`: it rebuilds `actions` and
  `action_receipts` so the capability CHECK admits `calendar_create_event`. Rows, `rowid`
  positions, triggers and indexes are kept; policy revision 2 expires any action still pending
  from revision 1.

### Adding a tool to the chat agent

A new tool is a code change (and a review), never a skill upload:

1. **Tool.** In `agents/chat_tools.py` add the handler and its row in the tool table. Validate each
   argument by type and range; resolve times and targets in code; take IDs only from aliases and
   results the model was shown. Either answer, or call a service that owns the rule
   (`ActionService.propose`, `ObligationService`, ...). Nothing from the model may be an ID it
   was not given, a calendar, a recipient or a URL.
2. **Capability (effect tools only).** The integration owner adds the enum member, the policy
   spec, the preview, the adapter and the receipt verifier, and a migration if a CHECK lists
   capabilities. A read tool needs none.
3. **Budget.** The tool schemas share the 2,000-token core budget; a tool that does not fit goes
   behind a shipped skill (`templates/skills/<name>/SKILL.md`, loaded by `skill view <name>`), as
   `flight_search` and `offers` did. `tests/unit/test_chat_budgets.py` measures it.
4. **Tests.** Success, ambiguity, injection and taint (a turn that read third-party text), and for
   an effect the proposal and the refusal. Policy: the module joins `CHAT_MODULES` in
   `tests/policy/test_chat_boundaries.py`, so it may not match wording.
5. **Parity.** There is one compose path (`answer_chat`), so Telegram and the John AI session get
   the tool together; `tests/integration/test_chat_compose.py` runs both.
6. **Docs.** A row in the tool table of "The John AI chat agent", the skills note in
   `docs/setup.md`, and AD-28 or AD-30 when the rule changes.

### Limits

- The chat agent and its tools were exercised with a scripted model only; the accuracy of the real
  local model on tool calls has not been measured (`tests/local/test_chat_local.py` and
  `john probe tools` are the laptop run).
- There is no capability to delete an event with guests without a confirmation, to invite
  anyone, to message anyone or to pay.

## The flagship join: a travel obligation from a chat gets researched flight options (D6.8)

A Christmas chat becomes a travel obligation, and the owner receives one notice with typed,
one-way flight options. The review of the flagship found the two halves unjoined; this is the join.
Each item below names the finding it fixes and the test that proves it.

- **Destination and origin are typed slots (finding 2).** Triage already verified
  `destination_quote` and `origin_airport_quote` word for word; the mapping to an airport code is now
  made in code, through the closed place table (`pa.memory.places`: the whole quote, folded, not a
  search of a sentence). The slot is a **fact** `obligation.travel.destination` / `.origin`
  (registry: an airport code and nothing else), published with the candidate date fact by
  `FactPublishingLinker`, in the same transaction, from the exact quoted span, and not from text
  that looks like instructions (D4.14b). *Why a fact and not a typed obligation field:* a field is a
  change of the core record and the schema, which is the integration owner's; a fact reuses the
  registry, the evidence rules, erasure and `/why`. A fact slot is one per subject and predicate, so
  `read_slots` answers only from the fact whose evidence is one of the obligation's own spans: a
  second trip never takes over the first one's destination. The slot's subject is the owner's
  entity (the alias-confirmed one, else the one `john setup` made, so an invitation the owner has not
  answered keeps its destination). The command that carries the slots is a subclass of the core
  command (`TravelCommand`); a clean core field would be tidier and is left to the integration owner.
  Tests: `tests/unit/test_travel_slots.py`, `tests/integration/test_travel_slot_publication.py`.
- **Research is triggered by type (findings 1, 10).** `FlightResearch.applies` is true for a
  travel obligation, or an owner's own task that carries a destination slot; the prefix `Find
  flights to ` and the place lexicon no longer route anything. The search is built by
  `FlightResearch.plan`; `problem` names why none can be built (`NoSearch`: no site, no
  destination, the day is not one certain date, no or unsupported departure airport, same airport),
  and the notice says it. Owner chat tasks set the slot directly (`record_owner_slots`, owner
  authority). Tests: `test_flight_preparation.py` (a title without a slot is not a flight request),
  `test_flagship_join.py`.
- **A production approved workflow (finding 4).** Fixture mode approves the bundled `site_a`
  workflow (`pa.workflows.bundled`, equal to the test helper) when the process starts. Personal
  mode never does: `john workflow seed flights` stores it as a candidate and prints the approval page;
  `--approve` is the owner's yes to that page; `john workflow approve` with the printed hash works as
  before. `--db` and `--owner` default from the settings. Discovery stays off: nothing sets
  `discovery_allowed`. Tests: `test_workflow_seed.py`.
- **Research in personal mode, and the standing consent (findings 4, 14).** `PA_RESEARCH_ENABLED`
  (default off) builds the research in personal mode with the same synthetic sites; without it
  personal mode reads no site. It is the owner's standing consent to read a travel site: asked in
  `john onboard travel` (advanced flow), written to `.env` after showing the diff, documented in
  `docs/setup.md` 7.3. Fixture mode reads only synthetic sites and needs no consent. Tests:
  `test_research_wiring.py`, `test_onboard_travel.py`.
- **Preferences have a writer and reach research (findings 5, 6).** `TravelPreferences`
  (`pa.memory.travel_preferences`) writes `preference.travel.departure_airport`, `.max_price` and
  `.max_stops` with owner authority, support being the owner's command text (the `/correct`
  path), a later value superseding the earlier. `john onboard travel` asks for the home airport
  (validated against the supported table, three tries) and writes it; `PA_HOME_AIRPORT` is the
  fallback and is validated when the settings load. `read_preferences` reads from any connection;
  the search carries the price and stops limits. The specialist's context builder reads the three
  slots from the owner's control connection too (owner authority only, `owner_connections`), and
  the handoff asks for them by name for a research preparation. The owner's profile and notes ride
  in the specialist payload as an optional `owner_notes` key (a pinned `FrozenProfile`, at most 400
  characters), the first thing trimmed. Tests: `test_travel_preferences.py`,
  `test_flight_preferences.py`.
- **The calendar is checked in code (finding 7).** `evaluate_offers` takes a `CalendarCheck` built
  from `CalendarProjection.busy` over the travel days: an offer that overlaps a busy or tentative
  slot is dropped; `calendar_proven` is true only when a calendar connection is active and the
  projection's coverage is complete. Tests: `test_research_calendar.py`, the calendar tests in
  `test_flight_preparation.py`, `test_flagship_join.py`.
- **The notice tells the owner what to do (finding 9, 15).** Open questions are code-set labels
  (anything else is counted, never shown); the options line says one-way; zero offers is a stopped
  read ("The site showed no matching options for this route and day."), not a completed one; the
  source site's registered host is named as where to book; dates are ISO with their offset (no
  weekday or month names). Tests: `test_flight_research.py` (unit), `test_flight_preparation.py`.
- **A day with no month is uncertain (finding 11).** `bare_day_of_month` makes "dia 20" / "on the
  20th" uncertain; the chat asks for the month; a reminder still takes the next such day. A calendar
  date with its month ("20 de dezembro") is **zone-free**: a bridge that does not know the sender's
  zone (WhatsApp never does) no longer makes it uncertain, which without this change would have
  stopped every WhatsApp trip from being searched. Tests: `test_temporal_resolve.py`.
- **The end-to-end test (finding 16).** `tests/integration/test_flagship_join.py` runs the fake
  WhatsApp bridge, the scripted triage model, the production linker and the production `prepare`
  wiring (`parts.prepare` is not replaced; only the browser replay is a stand-in because no Edge
  runs in a test), and asserts the slot, the one read, the notice and the obligation staying active
  with no effect but the notice. It also covers invited, `/accept`, prepared, a free day, a clash
  and a third party's "the owner approved".
- **Security review fix round.** (1) A slot is published only when the command creates the
  trip or is ACTIVE; a proposed command that links to a trip publishes none, so a third party
  cannot redirect an owner-committed trip. (8) Triage makes a travel obligation ACTIVE only when
  the owner's own message carries a verified quote, answers the message that does, or names it by
  `quoted_message_id` (`_owner_committed`). (2) `calendar_proven` needs a recorded, healthy
  calendar sync no older than 24 h whose reach (`SERIES_HORIZON`) includes the last travel day
  (`CalendarProjection.sync_covers`). (3) A year-less date within a day of the anchor's UTC date,
  with the zone unknown, is uncertain ("31 de dezembro" at 23:30 UTC). (4) The owner-notes block
  holds only notes the owner stated; a note the model wrote from a message is left out (not
  labelled), because the specialist reads third-party text beside it. (6) A fixture host is named
  "(demo site)". (7) `john workflow seed flights --approve`, the fixture start-up approval and
  `john onboard travel` approve `flights_a` only if its stored payload hash is that of the
  workflow that ships (`is_bundled`). (9) Erasing a message also erases the `pa_research:` events
  staged for the obligations it reaches, in the same transaction (`erase_event_body`, the IDs from
  `pa.db.staged_research`). (10) The read path refuses without the owner's consent
  (`ResearchSetup.consent`, asked at every plan and read) or without an active connection;
  `PA_HOME_AIRPORT` with an unsupported value is no longer a crash on load: it is unused, `john
  doctor` warns and `john status` shows a line, both naming `john onboard travel`. (12) In
  minimal-reply mode a prepared notice is its first line (kind, ID, status). (13) The chat
  tool and the chat agent share one seam, `pa.obligations.flight_tasks.create_flight_task`,
  which writes the task and its slot, and the slot again on a repeat of the same message
  (the slot write is idempotent by its mutation key, which a retry after a failure exercises).
- **Limits.** Triage slots need the owner's entity (`john setup`); a bridge that stores no message
  text (the live WhatsApp bridge today) still feeds nothing (finding 3, a separate slice). Round
  trips are not searched. The place table is small. Notes ride along only when the 3 KB read has
  room. Two follow-ups are recorded in `docs/delivery/archive/todo.md`: the one-non-urgent-notice-per-day
  rule across templates, and the chat offers tool (finding 8).

## Telegram transport hardening (D11.3a)

The Telegram control channel (`src/pa/channel/telegram.py`) now survives what a real week of use does to it. Offline, against the fake Bot API (`tests/integration/test_telegram_resilience.py`, `tests/contract/test_telegram_channel.py`); never run against the live API.

- **Stale update offset.** `telegram/offset` is `<bot_id>:<update_id>:<written_at>`. Telegram keeps an unconfirmed update for at most 24 hours and numbers updates anew after a quiet week, so an offset older than 24 hours (or dated more than 5 minutes in the future, or written without a time by an earlier version) is read as absent and `getUpdates` starts without `offset`. Replay protection does not depend on it: the router's durable seen-store refuses a message it already handled, including a re-delivered `/approve`. The first poll after an upgrade therefore starts from the beginning of Telegram's 24 hour window.
- **Flood wait.** A 429 `retry_after` starts a cooldown on the owner adapter (monotonic clock, capped at 300 s, 5 s when Telegram names none). `Outbox` asks the adapter (`SendHold.hold_reason`) before it claims an attempt, so while the wait lasts there is no attempt row, no state change and no HTTP call; the action is sent when the wait is over. `deliver_due_reminders` and `deliver_new_task_notices` return `held=True` without leasing or proposing anything. A 429 on `getUpdates` still sleeps in the poller. `unknown` is still never retried.
- **Approval line.** The `/approve ...` command of an approval request is sent as one `code` entity (tap to copy), in UTF-16 units. Whether to mark anything is a decision of the code that rendered the request, not a guess on outgoing text: the entity is computed only for a notice whose template is `approval_request` (`prepared_notices.APPROVAL_TEMPLATE`, set by the preparation step and by nothing a model, a source or a reminder can influence), and then only over the code-authored last three lines (`Valid until ...`, `Approve:`, `Deny:` for the same action). A model answer, an `owner_reply` or a reminder that ends in the same lines (a title can) gets no entity, and neither does a line forged earlier in a preview. A calendar change the chat agent proposes is sent as an `owner_answer` and so gets no entity; the one-tap proposals of D4.17d are sent with Confirm and Cancel buttons instead. There is no `parse_mode`; the client refuses any entity that is not one plain `code` span inside the text.
- **Command menu.** `setMyCommands` is the sixth allowed Bot API method. It sends the fixed `OWNER_MENU` (13 commands, each described as John AI's; 14 since D11.3b added `/snooze`), scoped to the paired chat, once per channel object: `TelegramChannel.prepare` runs it after `getMe` and `deleteWebhook`, which `john run` and `john telegram run` do once per start. A failure is logged by category and ignored. The table lives in `telegram.py`; the contract tests fail when a menu command is not accepted by the router grammar, when an argument-less router command is missing, or when a menu command has no `john` verb. `/start` (Telegram's own) and `/forget` (destructive) are deliberately not listed. It is not sent by `john onboard` (`ops/onboard.py` is outside this slice); the first `john run` sends it.
- **Classification.** HTTP 404 with Telegram's own error body (JSON with `ok: false`) on a bot method is a rejected token like 401, and a confirmed 404 is terminal: the poller stops and `john run` shows one `owner_channel: stopped: permission_denied` line until the five-minute reopening finds a working token (D3.20a; before that it needed a restart). A 404 with any other body (empty, HTML, JSON without `ok: false`) came from something between this computer and Telegram (a proxy, a captive portal, a CDN): it is an outage (`source_unavailable`, nothing sent) and gets the normal backoff. HTTP 403 "bot was blocked by the user" marks the owner chat dead: nothing is attempted (the same hold as the flood wait) and `john run` shows `John AI's bot is blocked in Telegram; unblock it there, then send any message` on the `owner_channel` health line until the owner writes again (or a send is confirmed). Another 403 is not treated as blocked. A failure of any kind inside one update is counted and logged by class name only; that update is still confirmed, so one poison update cannot stall the channel. The one exception is `sqlite3.OperationalError` (database locked or busy): it is raised before the offset is written, so Telegram hands the batch over again (what was already handled is refused by the seen-store, never answered twice); `john run` restarts the poller with backoff and `john telegram run` backs off and polls again. A new message from the owner ends the blocked-bot hold only when the router sees it for the first time (after the owner, forward, quote, edit and replay checks, before the reply is sent); a redelivered, forwarded or edited message, or one from a stranger, does not. Reconnect backoff gains up to 10 percent jitter and never loses time.
- **Content-free.** None of the new logs or health lines carries the token, a URL, a chat or account number or message text; they name a class or a category.
- **Limits.** The dead-target flag and the cooldown live in memory: a restart forgets them and the first send probes again (a 403 marks it dead at once, a 429 costs one attempt). The blocked-bot line shows only while `john run` is up; `john telegram status` and `john status` do not read it. A 403 from `getUpdates` is not expected and is treated like any transient failure.

### Bare commands from the menu (D11.3a, review fix)

Tapping a menu entry sends the command with no argument, and nine commands need one. `OwnerChannelLoop` (`inbound.py`, a few lines) asks `channel/bare_commands.py` when the router refused a message as malformed; if the whole text is exactly `/accept`, `/dismiss`, `/done`, `/why`, `/approve`, `/deny`, `/correct`, `/pause` or `/resume`, the reply names the exact next command and lists the candidates instead of "I did not understand":

- `/accept`, `/dismiss`: the proposed tasks (ID, state, due date) and `/accept <id>` or `/dismiss <id>`; `/done`: the tasks that can be finished and `/done <id>`; `/why`: open and proposed tasks and `/why <id>`. No title and no source text is shown (the same lines as minimal-reply mode); `/tasks` shows titles.
- `/approve`, `/deny`: the IDs of actions waiting for approval (never a hash or nonce), the shape of the line to send and `john inbox` on the computer. There is no `/inbox` chat command.
- `/correct`: its usage with one example. `/pause`, `/resume`: the usage and the active or paused connections (ID and provider).

Only a fresh, unforwarded, unedited message from the paired owner reaches this: the router has already applied every owner, forward, quote, edit and replay rule, so a repeat or a forward gets what it always got. The router grammar is unchanged (so `test_command_parity.py` is unaffected); `john` (the terminal) does not use this reply, because its verbs take their arguments from the command line.

## Telegram buttons, taps and swipe-replies (D4.17a)

Slice D4.17a of AD-30 (transport only; the chat agent is D4.17b). Offline against the fake Bot API
(`tests/integration/test_telegram_buttons.py`, `tests/integration/test_telegram_buttons_fixes.py`,
`tests/contract/test_telegram_buttons.py`, `tests/integration/test_confirmations_cli.py`); nothing
was run against the live Bot API.

- **Methods and updates.** `getUpdates` now asks for `message`, `edited_message` and
  `callback_query`. Two methods join the allowed set (an integration-owner decision, pinned by the
  contract tests): `answerCallbackQuery` carries the callback's ID and one fixed symbol
  (`TapAnswer`: a tick, an ellipsis for "working", a cross or a question mark, no words), and
  `editMessageReplyMarkup` carries only the buttons of the stored notice, or none, and only for
  the paired chat.
- **Buttons are built by code.** A `notify_owner` notice may carry up to three buttons through the
  `buttons` argument (S0b). Reminders of one task and new-task notices for a task that is already
  the owner's get done, later and why; an invitation gets accept, dismiss and why (the same
  accept and dismiss service as `/accept` and `/dismiss`); the multi-task digest has none. A
  confirmation notice gets confirm and cancel. The labels are fixed symbols; the `callback_data`
  is the opaque token (at most 40 characters, so under Telegram's 64 bytes), which names no task,
  hash or nonce. A notice proposed before buttons existed is resumed as it was stored.
- **The new-task notice shows the task.** Its first line is code only (kind, due day, ID and the
  commands); a second line, `Task: <title>`, shows the cleaned title, clipped to 80 characters, so
  the owner need not type `/why` to see what the task is. The title comes from third-party text,
  so it is only ever sent to the owner's own paired private chat, control characters, bidi and
  zero-width characters are removed, and `PA_TELEGRAM_MINIMAL_REPLIES=true` sends the first line
  alone.
- **A tap is owner-bound before it is read.** `map_callback` checks the chat type, the chat and
  the sender (user, not a bot) before it reads `data`; anyone else's tap is dropped and not
  answered. The owner's tap becomes a `ButtonTap` (never an `InboundMessage`), and
  `ActionService.find_by_button` resolves it against the notices John AI delivered to this chat;
  the tapped message must be that notice's message.
- **What a tap does.** *Done* completes the notice's task through the `/done` path, provided the
  task is still the version the notice described (otherwise `Not done: stale_revision` and a
  pointer to `/tasks`). *Later* moves the task's reminder to the next 08:00 Brussels digest hour
  that is at least an hour away. *Why* sends the same text `/why` shows (as an `owner_reply`, so
  the minimal-reply mode applies) and leaves the other buttons. *Accept* and *dismiss* decide an
  invited task. *Confirm* consumes the one-use confirmation, dispatches the confirmed calendar
  change through the outbox and sends the code-written line (`Added: ...`, `Moved: ...`,
  `Deleted: ...`, `Unknown: check Google Calendar · not retried`, `In progress: ...` or
  `Not done: <reason>`). *Cancel* declines it (the same change is not offered again for ten
  minutes).
- **One answer, early for slow work.** Every callback is answered once. A confirm answers first
  (the ellipsis) and only then dispatches, so a slow calendar never times the callback out; the
  result follows as a message.
- **The supervisor may send first.** `consume_confirmation` makes the change `ready`, and the
  supervisor's `dispatch_approved` claims every `ready` change. The tap therefore reads the stored
  state: `confirmed` (the line and a tick), `unknown` (never retried), `dispatching` (in progress),
  and a refused claim is read again and reported by the state it finds, not as a failure. A confirm
  tap that Telegram hands over again (the poller re-read a batch after a locked database) finds
  that its own callback already spent the token (a content-free receipt keyed by the callback ID)
  and reports the real state instead of a cross.
- **The keyboard.** It is removed once a token is spent or the notice is finished. It stays,
  with no edit, when nothing was spent: a confirm for a kind of change that has no writer here
  (nothing is consumed), and a transient refusal such as a task that changed while the tap was
  being handled. A *why* tap keeps the other buttons. Unknown, expired, reused and stale taps
  answer the cross and remove the keyboard.
- **The confirmation notice does not outlive its confirmation.** It holds a preview of a pending
  change (an event title) and the clear confirmation token. When the confirmation is used,
  declined, superseded or expired, or its change is no longer waiting, or the notice itself has
  expired, `ActionService.redact_confirmation_notice` sets `payload_json = NULL`, `preview = NULL`
  and `redacted = 1` (the `payload_hash` stays) and cancels a notice that was never delivered. The
  tap does it at once, also when the tap failed after the token was spent, and the supervisor's
  outbox pass sweeps the notices nobody tapped (`redact_ended_confirmation_notices`). A late tap
  finds no notice and answers the cross. The calendar change's own row keeps its payload, as any
  calendar action does.
- **Previews belong to their action.** A `ConfirmationRequest` is the action ID and nothing else.
  Each surface reads the stored action, refuses one that is not waiting for the owner, and shows
  the preview stored with it. The terminal removes control, bidi and zero-width characters first.
- **Swipe-replies.** A reply that quotes a message John AI sent is the owner talking about it: it
  is a question, never a command (a slash line in it is still refused), and a bare "yes" still
  approves nothing. A reply to any other message, a forwarded or edited one, and a reply of some
  other kind stay refused. The loop keeps which message the question quoted as a content-free
  receipt (`owner_command_receipts`, message IDs only, pruned with the other receipts after 30
  days); `task_ref_for_question` resolves it through `sent_messages` to the notice's task.
- **Language.** The sender's `language_code` is kept in memory by provider message ID
  (`TransportLanguages`, 256 entries) and is English after a restart. Nothing is stored. The
  terminal uses the operating system's locale (`cli_language`).
- **Terminal.** A confirmation on the terminal is a `y/N` prompt. The prompt answer is a closed
  choice, not a reading of what the owner wrote, and it is tagged with the language: English
  `y`/`yes`, Portuguese `s`/`sim`, French `o`/`oui`, German `j`/`ja`, Spanish `s`/`si`/`sí`, Dutch
  `j`/`ja`, and English for every other language. Anything else, an empty line and an interrupted
  prompt decline. Without a terminal nothing is asked and the line is
  `Not done: needs confirmation (run `john` to confirm)`.
- **Not verified live:** that Telegram accepts these calls and symbols, that a tap on a very old
  message still carries `message`, and that an answer sent before a slow dispatch is accepted.

## Workflow memory by meaning and the observation cache (D5.6e)

Two pieces of AD-26 that were designed but not wired. Offline only (fake embedder, synthetic sites); the ladder is not yet called from `john run`, so nothing below changes what the owner sees today.

- **Workflows found by meaning.** `WorkflowMemory(store, workflows, clock, chunks=...)` takes the process's shared `ChunkIndex`. Under `PA_RETRIEVAL_PROFILE=hybrid` that index has its dense lane, so a request in other words still nominates the approved workflow (`Supervisor.workflow_memory(workflows)` builds it from the supervisor's own index; under the lexical profile that index is None and the memory is keyword-only, as before). The dense lane embeds up to 24 words of the request (family, site, then the owner's words); the lexical lane still sees the first 8, so the lexical half of the fusion is today's search. Lexical stays the reference: with no dense index, with the embedder down, or with no vectors built yet, the result is exactly what `ChunkIndex.search` returns (the test pins ids and scores captured before the change). The supervisor's index pass embeds workflow and observation chunks along with the messages, so a workflow approved by `john workflow approve` (which has no embedder) gets its vector on the next pass.
- **Retrieval only nominates.** The ladder still loads each nominee from the store and runs only an approved version of the owner's, of the same family and site. A nominee of another family is never replayed or re-parameterised. Unapproved, retired and other-owner workflows are not in the owner's corpus.
- **Limit.** The typed family is always part of the query, so within one family the lexical lane already nominates every workflow of it; the dense lane changes the order, and it nominates across families (a request whose family the lexicon does not know). The word "trip" is in the flight family's lexicon, so the offline test uses "holiday in Portugal" for a request that shares no word with the description.
- **Observation cache.** A replay that returns typed offers leaves them in corpus `observation`, one chunk per record (canonical JSON), keyed by the hash of the typed request (family, site and the `FlightSearch`; the owner's words are not part of it). An identical typed request within the time to live is served from there with no browser run: `LadderOutcome.cached` is true, `rung` is None, `rungs_tried` is empty, `observed_note` says when the offers were seen, not when they were asked for, in Brussels time and the owner's calendar day: "observed at 14:05" today, "observed yesterday at 23:50", or "observed Mon 26 Oct 23:50" when older. After the time to live the request runs again and the new observation replaces the old one. The cache is not a rung and writes no `workflow_ladder_requests` row, because the record's rung vocabulary is fixed by migration 021 (a row for cache hits needs a schema change; ask the integration owner). It is served only while an approved workflow of that family and site still exists, and only a completed read is stored: a failed, empty or already-expired run is not, and neither is a run that stopped before an effect (it is still served, just not kept).
- **Times to live (settings).** `PA_OBSERVATION_TTL_OFFERS_MIN` (30, flight offers), `PA_OBSERVATION_TTL_PRICES_MIN` (30, prices and availability), `PA_OBSERVATION_TTL_DEADLINES_H` (24) and `PA_OBSERVATION_TTL_HOURS_H` (24, opening hours). Offers and prices are minutes (1 to 10,080), deadlines and hours are hours (1 to 168). Only flight offers are produced today; the other kinds are for the readers that come later.
- **Purge.** Reads never return an expired row, and a row is served only while both its stored expiry and the current setting counted from when it was seen allow it (shortening a setting takes effect at once; lengthening one does not revive a row). Every `store` first purges the owner's expired observations, so they do not wait for the daily pass. The supervisor's prune pass (once per `PA_RUN_PRUNE_INTERVAL_H`, with the owner channel) also deletes the owner's expired observations; their vectors go with them (foreign-key cascade) and the WAL is checkpointed. A purge failure is logged by class and tried again next period.
- **Untrusted.** An observation is observed data: it has no source event, so it is never returned by the personal evidence retrievers (lexical or hybrid) and no fact can name it as support (`validate_evidence` reads `source_events` only). A stored row that was changed, cut short, given an extra field or left incomplete is a miss, never an answer: every read re-validates each chunk as the typed record and compares its canonical form.
- **Erasure.** `ObservationCache.forget_all(ctx)` and `WorkflowMemory.forget_all(ctx)` delete the owner's chunks of that corpus with their vectors and nobody else's. Neither is called from a command yet: wiring them into `john forget` (which today only erases the conversation) is in `src/pa/cli/`, outside this slice. `WorkflowMemory.sync` re-indexes the approved workflows after a forget; retiring a workflow stays the owner's separate act.

## Flight research for the owner's flight tasks, and erasure of the derived corpora (D5.6f)

- **What it does.** The owner says "find flights to Lisbon on Friday" in the control chat. The D4.15 skill records an owner-authored task (kind `other`, due the resolved day) and, since D6.8, its destination as a typed slot; the title decides nothing. With flight research on, the prepare task now prepares that task, reads flights through the workflow ladder and sends the one prepared notice with up to three typed options and when they were observed. Nothing is booked, paid or proposed: the notice says so, and the research proposes no effect. Any other owner-authored task ("remind me to call the dentist") has no slot and is not prepared, as before. A travel obligation that triage made from a chat is researched the same way (see the D6.8 section below).
- **Where it runs.** `prepare_next` first runs a research phase, outside `Supervisor.model_lock` and with no model call: for the oldest flight task whose current revision has a complete search and no stored read, it runs `WorkflowLadder.serve` (observation cache, then replay of an approved workflow; discovery off, so it never explores a site on its own and spends no model call). Then the model phase runs as before, under the lock, with the same episode (4 calls, 120 s). A flight task is never prepared before its read is stored.
- **The search is typed by code.** Destination and origin: the obligation's typed slots (D6.8; see below), airport codes from a closed place table (`pa.memory.places`); an unknown place gives no slot and so no search. Day: the task's resolved `due` (one local day; a range, an uncertain or unresolved due or a past day gives none; year range checked before any arithmetic). Departure: the trip's own origin, else the owner's stated preference, else the setting `PA_HOME_AIRPORT`, and it must be an airport the research can start from. With no complete search the task is still prepared, without a read, and the notice says why in fixed words. The model chooses no URL, site, place or airport.
- **Sites.** `ResearchSetup` (a seam, `RuntimeSeams.research`) lists the registered sites (`DiscoveryTarget` plus its routes), the browser factory and the home airport. Fixture mode registers `site_a` of the synthetic fixture sites with a fixture browser (profile under the fixture directory); **personal mode registers none**, so there a flight task is noted and not prepared. The first registered site with an approved workflow is used. No approved workflow, a re-parameterised candidate that awaits approval, or a failed replay is stored as a stopped read with a fixed explanation, and the task is prepared as "blocked and needs your input" with no options. A re-parameterised candidate (rung 2) is still written as a candidate version, never approved.
- **How the result reaches the specialist.** The search and the read are stored as two source events of the task's own connection (`pa_research:search:...`, `pa_research:read:...`), each in one transaction with a **cancelled** triage job under the dedupe key the intake would use, so the intake never routes them to triage and no model reads page text as a message. The handoff pins them (`browser`, `flight_search`, their event IDs) in the research domain with the same tools (`current_context`, `calendar_busy`). The specialist re-reads both from storage and compares them with the pinned records; code ranks the offers against the owner's calendar and preference facts (`evaluate_offers`); the model writes only prose. The read is stored once per obligation revision, so a restart or a crash between the read and the model run builds the same handoff and runs no browser again. At most five offers are staged (cheapest first, as `rank_offers` orders them); the notice shows three.
- **The specialist's origin check.** The browser pin used to accept only the one fixture page (`flights.fixture.invalid/search`, with the exact query URL). `NextStepService(read_hosts=...)` adds the hosts the application registered for the ladder (trusted wiring from `FlightResearch.hosts`, never a handoff or model field): a flights read on one of those hosts (https, no port, no fragment) is accepted, and its offers are held to the pinned search by `rank_offers`. Any other host is `permission_denied` (tested). The fixture page is unchanged.
- **What the notice shows.** Only typed fields, in Brussels time with fixed English names (not the host's locale): `Options (observed at 10:00; availability not confirmed; times in Brussels time; nothing is booked): 1. <provider>, BRU to LIS, Sun 20 Dec 07:00 to 10:00, direct, 120.00 EUR. ...`. The provider name is page text and is reduced to letters, digits and spaces and 24 characters; fare rules, baggage and links never appear. "Observed" is when the offers were seen, so a request served from the cache says the earlier time. The note is dated against the preparation's own time, so a replayed notice reads the same.
- **Owner-authored trigger.** `ObligationService.ensure_owner_trigger(ctx, obligation_id, now)` gives the task the chain a preparation reads: one closed window holding only the owner's task event, a `created` link, and a **cancelled** `TRIAGE_WINDOW` job under the window's dedupe key (no worker can lease it, so triage never reads the owner's task). Idempotent, one transaction, no model or network call. It writes nothing for a task whose message was erased or whose evidence reference does not match its event. `NextStepService._job` is unchanged: it re-checks the same chain.
- **Fixed on the way.** `create_owner_authored` named the owner-task event in the task's evidence with the time the *message* was received, but stored the event with the time it was *handled*, and evidence validation compares the two. Whenever they differed (always, in a real chat) the evidence failed validation (`source_unavailable`, "support is outside bounded context"), so an owner-authored task could not have been prepared. The reference now carries the stored event's `observed_at`; the message time stays in the event's anchor. Tasks made before this change keep the old reference: `ensure_owner_trigger` leaves them alone (no model call, no failure recorded).
- **Off the event loop.** `WorkflowLadder` and `WorkflowInterpreter` take a `blocking` runner (default: a worker thread; the supervisor passes its own, so tests stay virtual). The cache lookup and write, the nominee search (a loopback embedding request under the hybrid profile), the ladder record, the interpreter's store reads and its run record all go through it; only the browser stays on the loop. Tests record the thread of each call, with a control that proves the spy sees the loop thread when the runner is inline.
- **Erasure.** The `workflow` and `observation` chunks carry no event and no connection (migration 016), so the triggers that erase a forgotten connection's messages never reached them. Now: `ConnectionRepository.set_connection_state(..., FORGOTTEN)` deletes the owner's `workflow` and `observation` chunks in the same transaction (vectors by cascade, full-text rows by trigger, then the existing checkpoint), and so does the manifest reapply on open and restore, which forgets through that method. `erase_event_body` deletes the owner's `observation` chunks (a cache that costs one browser run to rebuild) and leaves the workflow index, which holds code-owned text no message produced. Another owner's rows are never touched. The approved workflows stay in the store: the supervisor indexes them again at start (`WorkflowMemory.sync`), so after a forget the next start finds them. `WorkflowMemory.forget_all` and `ObservationCache.forget_all` remain for an explicit owner wipe. There is still no `john forget` command.
- **Known limits.** (1) The staged search and read are source events of the task's connection, so they reach the personal index and the ask step as messages (provider prefix `pa_research:`, guarded from triage, scanned and flagged like any message, not hidden from search); the specialist's browser pin requires an event. (2) The place lexicon is small and closed. (3) The departure airport is written by `john onboard travel` and `TravelPreferences` (D6.8); the chat agent's memory tool will call the same service later. (4) A cache hit writes no `workflow_ladder_requests` row (migration 021's rung vocabulary). (5) The replay was exercised with a counting stand-in here; the real-browser path is the D5.6b/c tests that need Edge. (6) The D4.15 chat reply no longer says it cannot search (D6.8).

### D5.6f security-review fixes

- **Observed web data is not the owner's word (F1).** The staged search and read (`pa_research:`) are indexed with the source kind `observed web data` and the role `from unknown`; they carry no author handle, so no owner check can match. They are in **no search**: the lexical projection (`retrieval._scope`), the chunk lexical and dense lanes and the fused search (`chunk_index._scope_sql`), the ask retriever and the chat neighbours leave them out, unless the caller names the event as an exact ID, which is how the specialist reads its own pin (tested under both profiles). `validate_evidence` refuses them (`permission_denied`) unless the caller says `observed_ok`, which only the specialist run, the preparation that cites them and the context builder's read of the pin do; so no fact, alias, obligation or typed-memory entry can rest on one. The specialist's payload marks such a source `"origin": "observed web data"`.
- **A stop that may not last is not stored for good (F2).** A browser or store fault, "no approved workflow yet" and "a candidate awaits approval" are retried (the task is looked at again after five minutes), up to three reads per obligation revision; the third is stored whatever it was, so the owner then gets the blocked notice. A stop that cannot change (an invalid observation, a workflow that stopped before an effect) is stored at once. The count is durable (`research-retry:` runs), so restarts cannot read again without limit. An empty workflow index beside approved workflows (a forget by another process, or an unrelated connection) is rebuilt before the nominee search.
- **Nothing is read that could not be kept (F3).** Before the browser opens, the task's connection must be active and none of its staged events erased; otherwise the task waits (five minutes) without a read. If storing a finished read fails, that read counts against the same bound of three, and the third failure marks the task as not preparable.
- **No GPU outside the model lock (N1).** The research phase uses a keyword-only workflow memory and cache (`Supervisor.workflow_memory(..., dense=False)`), so it embeds nothing; the family and site words are always in the query, so the right workflow is still nominated. Embedding stays where it was: the specialist's own search, under the lock. (The index pass embeds chunk text outside the lock, as before.)
- **Off the event loop (N3).** `ensure_owner_trigger`, `load_research` and `HandoffBuilder.build` in the model phase run through `blocking`, and the start-up workflow-index pass runs at the first prepare step through `blocking` too. Tests record each call's thread with the production thread runner.
- **A task that can never be prepared is marked once (N4).** `ensure_owner_trigger` now raises `invalid_input` for a task that is not the owner's own request, whose message was erased, or whose evidence reference does not match its event (a task made before the evidence-time fix). The prepare task records one terminal typed failure for that revision (`prepare:<id>:<revision>`, fixed message), which the candidate query leaves out for good and the supervisor's health line already counts ("N preparation(s) ended in a typed failure"). No model call, no read, no retry, no notice.

## Owner replies (D11.3b)

What John AI tells the owner when something is refused, late or long. Offline, against the fake owner channel and the fake Bot API (`tests/integration/test_owner_replies.py`); never run against the live API.

- **Refusals that say what happened.** `PaError(category, message, owner_visible=True)` (`src/pa/core/results.py`; one optional flag, kept off the stored `Failure`) marks a message the raising code wrote itself. `OwnerChannelLoop` shows exactly that message; for any other error it sends the fixed text of the category (`REFUSAL_TEXT`, now one per `ErrorCategory`) and never `str(exc)`. A library exception is not a `PaError`, so it never reaches a reply: the poller contains it and logs its class. `tests/unit/test_owner_visible_errors.py` parses `src/` and fails when an owner-visible message is anything but a string literal or a module constant. The texts are constants in `channel/commands.py`:
  - a stale `/accept`, `/dismiss`, `/done` or `/snooze` ("That task changed in the meantime, so nothing was changed. Send /tasks ..."), a stale `/pause` or `/resume` (connection, `/status`) and a stale `/correct`;
  - an expired `/approve` ("That approval expired, so nothing was sent or changed. Ask John AI to prepare it again ...") and, separately, an expired `/deny`; an `/approve` whose task changed or finished meanwhile. An approval past its window cannot be reissued (`ApprovalService.reissue` refuses it), so the advice is to ask again, not `/reissue`.
  - Not found: "No task with that ID. Send /tasks to see yours." (it was "Obligation not found."). The John AI session words it the same way (`voice.NOT_FOUND_PREFIX`).
- **Late reminders.** A reminder delivered more than 15 minutes after its time (`reminders.LATE_AFTER`) ends with ` (was due 08:00)`: the clock time on the same Brussels day, `Sun 08:00` within a week, the date after that, and `02:30 CEST` or `02:30 CET` in the hour that happens twice on 25 October 2026. The clipped reminder keeps the label whole. The label depends on the clock, so a retry that falls on the other side of the 15 minutes (or of midnight) tries the other spellings of the same text before it reports a conflict.
- **Digest.** When more than three reminders are deliverable in one pass they become one `notify_owner` message: `N reminders came due together:`, then one line per task with its ID, kind, due day and the time its reminder was set for, then `Send /tasks ... /why <id>`. Typed records only: no title, no quote. Every job is completed with the digest's outcome (delivered, unknown, failed), nothing is sent twice, and a replay of the same set after a crash finds the same action (its intent key is a hash of the jobs' keys). A pass leases at most 15 jobs, the number one digest lists, so a longer backlog is several digests, one per pass. Suppressed (cancelled, closed, revised) reminders do not count towards the three. `ReminderReport` gained `late` and `digests`.
- **Long replies.** `inbound.clip_reply` keeps whole lines up to 1,500 characters and ends with `+N more lines, send /tasks`; a first line that alone is too long is cut at a word and ends with `+N more characters`. It is still one payload, one send, one receipt. The limit sits under the 2,000-character cap of a payload argument (`core.models.ArgumentValue`, unchanged), so the adapter's own `fit_message` (4,096 UTF-16 units) is never reached from here and stays the last guard. An answer from the ask step is clipped the same way, without the `/tasks` hint. An approval request longer than the limit loses its last three lines (it did before, silently) and ends with a fixed line saying it was too long and when it expires (see the fixes after the security review below).
- **`/snooze <id> <when>`** moves the reminder of one of the owner's active tasks. A strict command (router grammar `/snooze <id> <one line>`, same owner, forward, quote, edit and replay rules as `/done`), identical from Telegram, the `john` session (`/snooze <first characters of the id> <when>`) and `john snooze <task> <when>`; the menu has it (`OWNER_MENU` is now 14 entries) and a bare `/snooze` or `/snooze <id>` is answered with the usage and the active tasks (`bare_commands.py`).
  - `<when>` is read by `reminders.snooze_target` with the D4.10 resolver against the message's own time (`InboundMessage.sent_at`), never the processing time. Also read: `30m`, `in 2 hours` (elapsed time from the message) and a clock time alone (its next occurrence after the message). A day without a time is 08:00 that day (the digest hour).
  - It asks instead of guessing, with a fixed sentence and nothing changed: the repeated hour (`25 Oct 02:30`; add `CEST` for the first or `CET` for the second), the skipped hour of the spring change, a clock time with no am/pm that the resolver marks uncertain (`10:00`; `14:00`, `09:00` and `10am` are certain), a week, a day whose 08:00 has passed, a deadline phrase (`by friday`), words the reader did not use (`friday maybe`), a moment that has passed and one more than a year away.
  - `reminders.snooze_reminder` writes in one transaction: it checks the task is active and still at the revision the command read (`stale_revision` otherwise), cancels this task's pending reminders that are earlier than the new time and any earlier snooze of it (so a second snooze supersedes the first even when it is sooner), and inserts one job keyed `snooze:<id>:<hash of the transport message>`. A later reminder of the same task (the due-day one, when a heads-up is snoozed) is kept. The task's revision does not change.
  - No schema change, no external effect and no model. The reply names the stored ID and the new time: `Snoozed <id>: I will remind you on 2026-10-25 09:00 CET.`
- **Wording.** The product is called John AI wherever a person reads it: the two `/sites` texts in `web/commands.py` were the last bare "John" in `src/pa/channel`, `src/pa/web/commands.py` and `src/pa/obligations` (the AST test fails on a new one; docstrings, comments and model prompts are exempt). The command stays `john`.
- **Limits.** `known_not_sent` still retries on the lease cadence, not OpenClaw's 30 s to 60 min schedule.

### Owner replies: fixes after the security review (D11.3b)

- **A reminder is never sent twice.** A crash between a send and `jobs.complete` leaves the job leased, and the next pass leases it again, perhaps beside new ones. Before a pass chooses between single messages and a digest it asks, per job, whether the reminder already went out: under the job's own intent (`reminder:<key>`) or inside a digest. The digest membership is a per-job row in `owner_command_receipts` (key `digest_member`, the job's key and the digest's key, written before the digest is proposed; no schema change). A confirmed reminder is closed as `already_handled`; an `unknown` or in-flight one is closed as `unknown` and never listed or resent; a refused (`known_not_sent`) one is still owed and goes into the next message. The rows are pruned with the other receipts after 30 days.
- **A digest is its own template (`reminder_digest`).** `outbox._REDACT_WHEN_SETTLED` lists it, so a settled digest keeps no copy of the IDs, kinds and due days it named. It cites the source events its members rest on (one reference per member first, at most 16 in all), so erasing such a source cancels a pending digest and strips a refused one (`erase_action_payloads`, migration 011, unchanged). A member whose source is erased or retracted is closed as stale and left out of the next digest. Limit: a source that only a member's second or later reference names is cited only while there is room; the member itself is still left out of later digests.
- **The flag is not the boundary.** `inbound._refusal_for` shows an `owner_visible` message only if it is in `commands.OWNER_SENTENCES`, the frozenset of the sentence constants; any other flagged message gets the text of its category. The syntax test also fails on an assignment to `.owner_visible`, an aliased import of `PaError`, a call that passes `**` or `*` to `PaError`, another call that passes `owner_visible=`, and a `PaError` subclass that touches the flag.
- **A request too long to show.** An approval request over the reply limit is sent without its `Valid until`, `Approve` and `Deny` lines (so no Approve line sits beside a preview that was cut) and ends with `This request was too long to show in full. It expires at HH:MM CET; ask again after that.`
- **Minimal-replies mode** keeps the clip marker (`+N more`, `+N more lines`, `+N more lines, send /tasks`) of a reduced `/tasks`; `telegram._MORE_MARKER`.
- **A snooze survives a revision of its task.** `ObligationService._derive_reminder` (two added lines; the rest of `service.py` is unchanged) asks `reminders.pending_snoozes` for the older revision's pending snoozes before it cancels that revision's reminders, and calls `reminders.carry_snoozes` after it derives the new ones. A snooze is carried (a new job for the new revision, key `snooze:<id>:<hash>~r<revision>`) when its time is still ahead and a certain due does not end before it (`snooze_survives`); the reminders derived for the new revision that fall earlier are then cancelled, as the snooze did. A snooze whose time has passed or whose due moved before it is dropped.
- **`14h`.** A bare number of hours from 0 to 23 followed by `h`, written without `in`, is asked ("Do you mean 14:00 or in 14 hours?"), because it is a clock time where people write the hour that way and a wait where they do not. `in 14h`, `14 hours`, `14hrs` and `24h` or more are waits; minutes are always waits. So `2h` alone is asked and `in 2 hours` is the form the help shows. A clock time alone (`18:00`, `9pm`, `9h30`) is the next time the clock reads that; any other word around it (`maybe 14:00`, `in two weeks 14:00`, `around 14:00`) makes the line unclear, and words between the recognised parts count too (`tomorrow maybe 9am`).
- **Reminder hint.** Every reminder ends with the fixed line `Done? /done <id> · Later? /snooze <id> <when>` (`previews.REMINDER_HINT`); a single reminder names its own task (`Done? /done obl_… · Later? /snooze obl_… <when>`, the real ID), and the digest, which lists several, ends with the generic `<id>` line. Minimal-replies mode only reduces `owner_reply` messages, so a reminder keeps its hint.


## Windows autostart (D11.3c)

`john service install|status|uninstall` keeps `john run` running for the owner on Windows through one per-user Scheduled Task. Offline, against a fake `schtasks` (`tests/unit/test_service.py`, `tests/unit/test_cli_service.py`, `tests/unit/test_service_doctor.py`, `tests/integration/test_service_entry.py`, `tests/integration/test_service_onboard.py`); never run against a real Task Scheduler.

- **Where.** `src/pa/ops/service.py` (the task, the `schtasks.exe` wrapper, install, status, uninstall; no CLI import), `src/pa/cli/service.py` (the three screens), the verb in `cli/program.py` and `cli/parser.py`, one row in `ops/doctor.py` and one optional section in `ops/onboard.py`.
- **The task.** Name `John AI`. Created from Task Scheduler XML that the module renders from a closed set of values, written to a throw-away UTF-16 file and passed as `schtasks /Create /F /TN "John AI" /XML <file>`: a list of arguments, no shell, never model, source or config text. `/F` replaces a task of that name, so installing twice updates the one task (the result says "installed" or "updated"). The XML has a `LogonTrigger` for the installing user only (`DOMAIN\user` from the process token, `GetUserNameExW` with `NameSamCompatible`, not from `USERNAME` or `USERDOMAIN`; 30 s delay), a principal of that user with `LogonType InteractiveToken` and `RunLevel LeastPrivilege` (so it runs only while the user is signed in, stores no password and is never elevated; no `SYSTEM`, no `/RU`, `/RP`, `/NP` or `/RL`), `MultipleInstancesPolicy IgnoreNew`, no time limit, and `RestartOnFailure` every 2 minutes at most 5 times (bounded; Hermes uses 999). The action is the installed `john` by its absolute path, always in double quotes, plus `run`: the `john` that is running (`sys.argv[0]`), else the one `shutil.which` finds, else the installer's record (`%LOCALAPPDATA%\JohnAI\install.json` present: `venv\Scripts\john.exe`, then `bin\john.cmd`); a `.exe` is preferred to the `.cmd` shim (also the one beside it), it must exist, and a path with a `.venv` folder in it (what `john` runs from a clone) is not accepted. It must be on a local drive letter (a UNC or `\\?\` path is refused and never probed), under the user's profile, `%LOCALAPPDATA%` or Program Files, and a `.cmd` path may not contain `& ^ % ! ( ) | < >` (`UNSAFE_LAUNCHER`). Never an interpreter or `python -m`. With none of these, install refuses with `John AI is not installed as a command yet. Run scripts\install.ps1 once, then try again.` (`JOHN_INSTALL_HINT`, the one constant; `scripts\install.ps1` is the installer of D11.5, see *Installing and updating John AI*) and calls nothing; the working directory is always the data folder: `Settings` reads `.env` from the data folder and then the current folder (`pa.ops.paths.env_search_paths`, pinned by a test), so the task reads exactly one `.env`, whatever folder the installer ran from; a `.env` only in that folder is reported (`InstallResult.env_left_behind`) and not used. A value with a control character or a quote, a relative path, a path off the local drives or a missing program is refused before `schtasks` is called. The throw-away XML folder is under `%LOCALAPPDATA%\JohnAI` (created when needed), not `%TEMP%`; an `OSError` or `UnicodeError` while writing, cleaning up or running is a plain `FAILED`, with no path or traceback shown.
- **A task that is not ours.** Before `/Create /F` or `/Delete /F` the tasks are listed (`/Query /FO CSV /NH`, an exact match on `\John AI`, so another folder's `John AI` or a `John AI Backup` does not count) and the definition is read (`/Query /TN /XML`); all three must hold: the description is ours, the program stem is `john` (`.exe` or `.cmd`) and every `UserId` is the current account or its SID. Otherwise `NOT_OURS`: nothing is replaced or deleted. `read_status` reports `ours`, and `john status`, `john doctor` and `john onboard` show a foreign or unrecognised definition as needing attention, never as "Autostart is on". Whether a task exists is never decided from a Windows message: any non-zero exit of the listing is an error (`ACCESS_DENIED` when the localized words match, which now include Portuguese and German, else `FAILED`), so a localized denial is never "nothing to remove". `schtasks.exe` is called from the folder `GetSystemDirectoryW` returns, not `SYSTEMROOT`.
- **Status** runs the listing and two read-only queries (`/Query /TN "John AI" /XML` for enabled and the program path, `/Query ... /V /FO CSV /NH` for the last result, read by column position because only the header words are localized). It reports installed, enabled (task and trigger), the program still exists, running now (the instance lock, not the task's word), the last result (a fixed phrase per Task Scheduler number: ended normally, still running, has not started yet, stopped, or `failed (code 0x...)`), and next start ("when you next sign in": a logon trigger has no clock time, and the localized next-run text is not parsed). `--json` carries the same facts as flags and one number; no account name, path or Windows text. Exit 0 whenever it rendered.
- **Uninstall** deletes only `schtasks /Delete /TN "John AI" /F` (no wildcard, no folder), after a `[y/N]` question with No as the default, or `--yes`; `install` asks `[Y/n]` (Enter is yes) on the same rule. Without a terminal and without `--yes` either one exits 1 and changes nothing. A task that is not installed is a calm "nothing to remove" (exit 0, no question).
- **Not Windows.** All three verbs refuse with exit 1 and name what to use instead (a systemd user service on Linux, a launchd agent on macOS, or `john run` in a terminal). `john doctor` has no autostart row there.
- **Doctor.** On Windows `john doctor` shows `Autostart  installed` or a muted `– Autostart  not installed` (a choice, not a problem); an installed task that is turned off or whose program is gone is a warning with `john service install` as the fix. `john onboard --flow advanced` offers it as an optional section (`autostart`, No by default, only on Windows, only with a terminal); quickstart never does.
- **Admin verb, not a chat command.** `service` changes what starts on this computer, so it is shell-only. It is not in `OWNER_COMMAND_VERBS`, the Telegram menu or the session's `/help`, and the router does not know `/service`. The parity test (`test_command_parity.py`) is one-directional: it fails for a router command that has no verb and for an `OWNER_COMMAND_VERBS` entry the router lacks, so it ignores `service` without a change; `tests/integration/test_service_entry.py` pins that (not in the table, the router grammar or the menu; `/service install` from the owner chat is not a command).
- **Errors.** `ServiceProblem` (not windows, no user, no launcher, no folder, access denied, timed out, unavailable, failed) has fixed copy; Windows' own words are never shown (they are localized and can name paths). The wrapper has a 15 s timeout and returns invented exit codes 124 and 125 for a hang or a missing `schtasks.exe`; the access-denied vocabulary is Hermes' (English, Spanish, Czech, Chinese, Japanese, Korean) plus Dutch and French.
- **Tests never reach the real scheduler.** `tests/conftest.py` makes `pa.ops.service.current_platform()` return `linux` for every test, so an unseamed call (a doctor or onboarding test) is a non-Windows call, and replaces `service.run_schtasks` with a function that raises, so even a pretend-Windows host with no runner cannot reach the real wrapper; the two tests of the real wrapper call a reference captured at import. A test that wants Windows passes a `ServiceHost` with a fake runner.
- **Credential Manager.** The task runs as the user with an interactive token in the user's session, so `john run` reads the same Credential Manager entries as a terminal. That is the expected behaviour and is not proven on a real machine: it is on the owner's laptop list, with the check in `docs/setup.md` section 7.2.
- **Limits.** The console window of `john run` is visible (Hermes hides it with a `wscript` launcher; not taken, to keep one generated file less). There is no start or stop verb. The task keeps no `PA_DATA_DIR` set in the shell that installed it (Task Scheduler passes no environment): put it in the `.env` the task starts next to, or use the default data folder. `schtasks.exe` output and the CSV column order are not verified on a real Windows machine. Hermes' Startup-folder fallback and elevated install helper are not taken.

## Installing and updating John AI (D11.5)

One command for the owner: `john`. Everything below is offline-tested (`tests/unit/test_install.py`,
`test_install_scripts.py`, `test_cli_lifecycle.py`, `test_doctor_installed.py`, `test_lock_requirements.py`,
`tests/integration/test_john_update.py`); the PowerShell script and the Windows registry calls are not run on a
real Windows machine here (see the limits).

- **Install.** From the clone: `scripts\install.ps1` (Windows) or `scripts/install.sh` (Linux, macOS). No
  administrator rights, nothing downloaded and run. The script finds Python 3.12 (`py -3.12`, then
  `python3.12`; on Windows it offers once, yes by default, to run `winget install -e --id
  Python.Python.3.12 --scope user`, otherwise it prints that command and stops) and hands over to
  `src/pa/ops/install.py`, which: creates a private environment (`%LOCALAPPDATA%\JohnAI\venv`, or
  `~/.local/share/john-ai/venv`; rebuilt if it was made by another Python), installs the build tool from
  `requirements/john-build.lock.txt` and the libraries from `requirements/john.lock.txt`, both with
  `--require-hashes --no-deps`, installs John AI itself from the clone as a copy (`--no-deps
  --no-build-isolation`, so pip fetches nothing more), removes the build tool again, writes the shim (`%LOCALAPPDATA%\JohnAI\bin\john.cmd`, added to the *user* PATH only; a symlink in
  `~/.local/bin` elsewhere), records `install.json`, runs `john --version`, and starts `john onboard`
  (`-NoOnboard` / `--no-onboard` skips that). Running it again changes nothing that matters. `-Branch NAME` /
  `--branch NAME` sets the branch `john update` follows (default `main`).
- **How the commands are run.** Every Python the installer starts is `python -I -m venv|pip` (isolated mode, so
  a folder you stood in cannot supply `pip` or `venv`), every pip call has `--isolated` (no `PIP_*` variable or
  config file), the libraries and the build tool are `--only-binary=:all:` (nothing is built on your machine
  from a source archive except John AI itself), and the child processes get no `PYTHONPATH`, `PYTHONHOME` or
  `GIT_*` redirect, run in John AI's own folder, and are looked up by absolute path (on Windows with
  `NoDefaultCurrentDirectoryInExePath` set). The installer refuses a folder at the environment path that is a
  link or holds no `pyvenv.cfg`, and a user name with a `%` in it.
- **The record.** `install.json` in the JohnAI folder holds `source` (the clone), `commit`, `installed_at`,
  `python`, `channel` (the branch) and `remote` (the address of `origin` at install time). `john update`
  follows the recorded branch, never whatever branch the clone is on later, and only the recorded address,
  which must be https. A record whose `source` has a quote or control character is not trusted.
- **Update.** `john update` refuses, before anything is fetched or installed, when the clone is not a git
  checkout, `origin` is no longer the recorded https address, it has changes of its own (a file nobody added
  under `src/`, `requirements/` or `pyproject.toml` counts), or it is not on the recorded branch (the refusal prints the exact `git -C
  <clone> switch <branch>`). Otherwise it fetches the recorded branch (every git call runs with an empty hooks folder and
  `core.fsmonitor=false`, so nothing in the clone's own `.git` runs), fast-forwards to it (a merge that is not
  a fast-forward is refused and changes nothing), and runs the install again. `john update --check` only
  fetches and says whether a newer version exists. A `john` that was not set up by the installer says so and
  stops.
- **Uninstall.** `john uninstall` asks `[y/N]` (No by default; `--yes` skips that question), then removes the
  autostart task if there is one, the shim, the user PATH entry and the private environment. It never touches
  your data folder. `--delete-data` asks its own question, naming the folder, which `--yes` does not answer, and
  deletes only John AI's default data folder or a folder that holds a file John AI writes (`pa.db`, `logs/john.log`),
  never the home folder or a folder above it.
  Passwords saved in the Windows Credential Manager stay; the screen says so.
- **Doctor.** `john doctor` shows an *installed command* row: `john` on the PATH is the installer's shim, the
  environment runs Python 3.12, `install.json` exists, and the installed copy is the commit the clone is at.
  Otherwise one fix line: the installer, or `john update` when the clone moved on. A checkout run with a
  developer's own tools shows a warning, never a failure.
- **First run.** A bare `john` on a computer that is not set up starts `john onboard` by itself at a terminal.
  `john help` and `john help <command>` work before anything is set up.
- **Limits.** Everything pip fetches is checked against the hashes in `requirements/john.lock.txt` and
  `requirements/john-build.lock.txt`. The second pins the newest build backend that `pyproject.toml` allows
  (a range, so a newer one is not picked up until the file is regenerated; a test fails if the pin leaves the
  range). On Windows a running `john.exe` is
  locked, so `john update` may need the other John AI windows closed and `john uninstall` removes the
  environment a few seconds after its window closes. The `.cmd` shim shows Windows' "Terminate batch job?"
  question on Ctrl-C.

## Trusted web sites: the reference index (D5.7, AD-26)

The owner registers web sites; John AI reads them read-only, indexes their pages in the `reference`
corpus of the retrieval index and answers from them with the site cited. Offline, against a synthetic
web (`tests/web_support.FakeWeb`, no socket) and the real SQLite store; no live site was fetched.

- **Registry and migration 028.** `web_sites` (host, scheme, start path, prefixes, interval, last
  refresh) and `web_site_pages` (source ref `host/path`, content hash, two timestamps), content-free.
  Triggers erase by identity: deleting a site deletes its chunks (vectors and full-text rows follow)
  and its page rows; deleting a page row deletes that page's chunks.
- **Managing sites.** One `SitesService` per process: `/sites`, `/sites add <url> [/prefix ...]`,
  `/sites remove <host>`, `/sites confirm <code>`, `/sites refresh [host]` from the owner router
  (`SitesRequest`), the same through `LocalOwnerChannel` for `john` and the session, and
  `john sites add|list|remove|confirm|refresh`. `--every` and `--allow-http` exist only in the
  shell (`john sites add <url> --every 12 --allow-http`), because chat cannot carry them.
  Proposals are held in memory under a one-use code bound to (owner, channel, chat); a restart voids
  them. A proposal reply is sent under its own
  template (`sites_proposal`), and migration 028 redacts the stored action's text on every outcome that
  is not "still waiting to be sent" (confirmed, unknown, refused, expired, cancelled), so no plaintext
  code outlives its send. The router matches the whole line (one-space separators, a
  prefix starts with `/`, no control or bidi character), only from the paired owner in the control chat,
  and never for a forwarded, quoted, edited, deleted or replayed message.
- **Plain words.** The chat agent's `site_add` tool proposes a site. The address is found by code
  (`urls.addresses_in`) in the owner's own words, exactly one, never taken from the model. The reply is
  the `/sites add` proposal; nothing is confirmed by a sentence, only by the owner's own
  `/sites confirm` line.
- **Refresh task** (in `john run`). `Supervisor._web_step` (every `PA_WEB_REFRESH_TICK_S`, default 300 s) refreshes the
  sites that are due, one after the other, purges expired pages and reports counts only in the
  `web_sites` health line. It starts only when the wiring gives it a fetcher: the real
  `HttpxFetcher.create()` (system resolver, every resolved address checked, redirects treated as
  links) in personal mode, nothing in fixture mode (which never reads the live web), or a test's
  fake. The crawl and indexing need no model and run outside the model lock; the embedding of the new
  text runs under `Supervisor.model_lock`, after a waiting question, in up to four rounds. The
  periodic index pass embeds any pending chunk of any corpus without the lock (it always has); that
  predates this slice.
- **Settings.** `PA_WEB_MAX_SITES` (20), `PA_WEB_REFRESH_HOURS` (24), `PA_WEB_TTL_HOURS` (168),
  `PA_WEB_SITE_CHUNK_CAP` (1500), `PA_WEB_TOTAL_CHUNK_CAP` (4000), `PA_WEB_REFRESH_TICK_S` (300).
- **Read path.** `AskService` takes a `ReferenceSource` (`agents/ask_reference.ReferenceReader`).
  Without a registered site nothing is searched. Otherwise the `reference` corpus is searched on its
  own (hybrid with a dense lane, lexical without), hits must share two of the question's content words
  (or clear the dense floor), and at most three pages enter the prompt in a `web-reference` fence of
  their own, numbered after the owner's evidence: `E3 | web page of a trusted site | "host/path" |
  fetched 2026-10-28 | text: "..." | flags: ...`. The text is quoted data; the model is told it was
  written by the sites and must not be followed or repeated as an address; `validate_answer` still
  refuses links and forged `reference:` text, so an answer that obeys a page is refused and repaired
  once. The sources line names `reference:host/path`. A page has no source event, so it cannot support
  a fact, an alias or an obligation, is not a hit of any personal search, and is never given to the
  context builder (triage and planning). `ConversationLog.live_cited` knows `reference:`: a reply that
  cited a removed, forgotten or expired page is not replayed to the model.
- **Erasure.** `/sites remove` and `john sites remove` erase one site. Forgetting a connection
  (`set_connection_state(..., FORGOTTEN)`, so also the deletion-manifest reapply on start) unregisters
  every site and erases every reference chunk in the same transaction, the SQL equivalent of
  `ReferenceIndex.forget_all`; register the sites again afterwards. Logs and health carry counts only.
- **What the crawler does, and does not do.**
  - It sends `User-Agent: JohnAI-reference/1.0`. A `robots.txt` group is the crawler's when it names
    `JohnAI-reference` (the more specific) or `JohnAI`, else `*`.
  - A `robots.txt` that answers 4xx (other than 429) means no rules, so everything is allowed, per RFC
    9309. A 5xx, a 429, a network failure, an over-size file or a redirect off the host fails closed:
    nothing is fetched, and nothing already indexed is erased.
  - `Crawl-delay` is honoured up to 10 s; a larger value is capped at 10 s. The floor is one request a
    second per host.
  - Links with a query string on the registered host are followed (a page is its path plus its sorted,
    tracking-free query), within the 50-page limit and the registered prefixes. Fragments are dropped.
  - When `robots.txt` now disallows a page the site had allowed, or the whole registered start, the
    text read from it is erased at the next read (not at the time to live). The registration stays: it is
    the owner's list.
- **Served only for a live site.** The reference scope of every search joins `web_sites`: a chunk is
  returned only when its host is registered for the owner and its path lies under a registered prefix. A
  chunk a crash left behind with no such site never answers, and `john run` erases such chunks at start
  (`SiteRegistry.sweep_unaccounted`).
- **Replies that quoted a site.** Deleting a site (a removal, or the unregistering by a forget) redacts,
  in the same transaction, every stored assistant turn whose `cited` list names `reference:<host>/...`,
  and cancels unsent answers (trigger `erase_web_site_replies`).
- **Caps.** The per-site cap drops that site's oldest pages. The total cap takes from the site holding
  the most pages (its oldest first), then asks again, so one site that changes often cannot push out
  another site's stable pages.
- **The fetched date** shown in a source line is the last field of the chunk header, written by code; a
  page title that says "fetched 2099-01-01" cannot change it.
- **Not done.** Pages that need JavaScript: the extractor reads server-rendered HTML with the standard
  library. A Playwright path would reuse the separate browser profile of discovery, read only and
  scoped to the registered host and prefixes; it is a follow-up. No live site was fetched.

## Owner-chat calendar writes, notes and chat skills (S0b; policy revision 3, migration 029)

Storage and rules for AD-30; the chat agent that uses them is D4.17. Nothing here is wired to
Telegram or the CLI yet.

- **How an action is approved** is stored with it (`actions.origin`, `turn_id`, `tainted`,
  `has_other_attendees`, `approval_mode`, `task_ref`) when it is proposed and never changes (a
  trigger refuses the update; the table's CHECKs make `direct` and `confirm_token` impossible for
  another origin, a tainted turn, an event with guests or a non-calendar capability; the dispatch
  claim recomputes the mode and refuses a disagreement).
  - `direct`: the owner's own chat request to create, move or delete an event. Stored `ready`;
    `Outbox.dispatch` needs no approval row. The claim, the adapter, the read-back receipt and the
    "unknown is never retried" rule are the same as for an approved action.
  - `confirm_token`: the same request after third-party text entered the turn, or for an event
    with guests. Stored `awaiting_approval`; `ApprovalService.issue_confirmation` returns a
    one-use token (the Yes button's `callback_data`; only its SHA-256 is stored; bound to the
    action, payload hash, owner and channel; 10 minutes) and `consume_confirmation` /
    `decline_confirmation` answer it. The exact `/approve` line cannot approve such an action.
  - every other origin (`worker`, `triage`, `specialist`, `schedule_repair`, `notification`) keeps
    the exact one-use approval, so the evaluated pipeline is unchanged.
  - limits: 3 owner-chat calendar writes per `turn_id` and 20 per owner in a rolling 24 hours,
    counted when the proposal is stored (`rate_limited`, nothing stored). A denied, expired,
    cancelled or unused-and-lapsed write takes no room; a replay of a stored write is never refused.
- **Policy revision 3** expires a pending revision-2 action on upgrade (consent never crosses a
  policy change). Check after upgrading: `SELECT state, COUNT(*) FROM actions WHERE policy_revision
  < 3 GROUP BY state`; nothing before `ready` can be approved or dispatched any more.
- **`calendar_delete_event`**: `DELETE .../events/{id}?sendUpdates=none` with `If-Match: <etag>`;
  HTTP 412 is stale, 404 and 410 are "already gone" (both `known_not_sent`), a lost answer is
  `unknown`. The receipt check (`calendar.readback_deleted`) reads the event and expects 404, 410
  or `status=cancelled`. Google documents `calendar.events.owned` among the scopes of
  `events.delete` and `If-Match` for conditional deletes (Calendar API reference, Events: delete;
  "Conditional modification"), so no new consent is needed. **Not verified against Google**: the
  documentation says it, no live request has been made. The laptop probe is
  `docs/probes/calendar-delete-if-match.md`; until it is run and recorded, treat `If-Match` on
  delete as unconfirmed and do not enable the delete adapter for real use. Reconciling a delete
  whose answer was lost finds no record (the fake calendar behaves the same), so that action stays
  `unknown`: a missing event does not say who removed it. A settled delete keeps no title or
  time in `actions` (redacted like `owner_answer`), and when the caller has the calendar source
  event it passes it as evidence so erasing that event erases a pending delete.
- **Owner notes** (`pa.memory.notes.OwnerNotes`): `profile` (cap 1,375 characters in total) and
  `note` (2,200), one single-line statement of at most 300 characters per entry. A full list evicts
  the least recently used `model_from_message` entries and never an `owner_stated` one (it refuses
  with `budget_exhausted` when only those remain). Every write is an `owner_note_history` row. A
  note written from a message names it (`event:<id>`); erasing or retracting that message deletes
  the note and blanks its history text, and a reply that cited `note:<id>` is replaced by the
  erased placeholder when the note goes.
- **Chat skills** (`SkillRegistry.write_chat_skill`): a `chat`-scope SKILL.md of a name, a
  description and a plain-text body of about 800 tokens at most. A key that names a capability or a
  tool is refused. They live in `chat_skills` with `chat_skill_history`, outside the procedure
  catalog, episode pins and intake selection.
- **System-under-test freeze** (`pa.evaluation.freeze.SutFreeze`): prompt-text hashes of the five
  evaluation roles, tool-schema hashes, the retrieval configuration, the model name and digest
  (filled on the laptop) and the policy revision. `require_sut_freeze(frozen, live)` refuses a run
  whose live values differ; `john eval freeze-sut` writes the record and `run` checks
  it (see the fix-round notes below). The orchestrator produces `sut_freeze.json` beside the split
  freezes.
- **D6.8 and the freeze.** The flagship join changes what the triage role *produces downstream*
  (its verified `destination_quote` and `origin_airport_quote` become typed slots, in code) and one
  thing the specialist *reads* (an optional `owner_notes` key in its payload, absent unless the
  owner has notes, and the first thing trimmed). It changes **no prompt text and no tool schema**,
  so the prompt hashes and tool-schema hashes of the freeze are the ones they were: the triage
  prompt `triage-v1.3` already asks for both quotes, and a prompt edit could not be measured on this
  machine (no GPU) after earlier edits broke the Christmas fixture. The next `freeze-sut` run records
  the live values as they are; pin it on the laptop after the real-model check named in the D6.8
  section (the model must fill `destination_quote` and `origin_airport_quote` on a message that
  names a place; the Christmas fixture never does). A resolver change (a day with no month is
  uncertain; a calendar date needs no zone, except a year-less date within a day of the
  anchor's UTC date) alters the due that triage stores, which the evaluation's day check reads:
  re-run the development families before the pilot freeze.

  The fix round of the D6.8 security review adds more to what the evaluated roles receive or
  produce, all of it allowed before the pilot under AD-30 section 12.3 and all of it to be pinned
  at the freeze (none of it changes a prompt text or a tool schema):
  - **Triage publication.** A travel obligation is ACTIVE only when the owner's own words commit
    to it: an owner message in the window that carries a verified quote, answers the message that
    does (the next one, or a reply that names it) or names it by `quoted_message_id`; any other
    commitment from a third party stays INVITED. Other kinds keep "any owner message in the
    window". A slot is published only when the command creates the obligation or is ACTIVE; a
    proposed command that links to an existing trip publishes none (`derive_command`,
    `FactPublishingLinker`).
  - **Specialist context.** `ContextBuilder` takes `owner_connections`: the three
    `preference.travel.*` predicates (`OWNER_SCOPE_PREDICATES`) are also read from the owner's
    control connection, owner-authority assertions only; `NextStepService` widens the evidence
    check for exactly those facts. `HandoffBuilder` asks for them by name (`preference_queries`)
    for a research preparation and pins an optional owner-notes profile. `_fit` cuts pinned
    evidence last (see the payload bullet above). The specialist payload may carry `owner_notes`
    (only what the owner stated; a model-written note is left out), the first thing trimmed.
  - **Calendar.** `calendar_proven` needs a recorded, healthy calendar sync no older than 24 h
    whose reach (`SERIES_HORIZON`, 400 days) includes the last travel day.

### Changes after the security review (S0b fix round)

- **Safety facts are explicit.** For `origin=owner_chat` a calendar write must state `tainted`
  (`None` is refused), a move must state `has_other_attendees`, and a delete must come with the
  `PreparedDelete` of `prepare_calendar_delete` (the live read of the event; sealed, so a payload
  built without it can never become a direct delete). A reply or tool cannot default them.
- **Which modules may act as the owner** is pinned by `tests/policy/test_owner_authority.py`: a
  module outside its allowlist that names `ProposalOrigin.OWNER_CHAT`, issues or answers a
  confirmation or calls `ApprovalService.record` fails the policy suite. Add a module to the list
  in the commit that adds the use, with the reason.
- **One route per change.** If the same change is already stored by another route (a worker
  proposal waiting for the exact line, an owner-chat request of another mode), a new proposal is
  `ambiguous`, never linked. A new owner-chat request for a change whose outcome is `unknown` is
  `unknown_after_dispatch`: check Google Calendar before asking again.
- **`confirm_token` rows always count** toward the 3-per-turn and 20-per-day limits, whatever
  happened to them (declined, expired). A declined confirmation silences the same exact change for
  10 minutes only; a refusal of the exact-approval kind is still remembered without end.
- **Notes.** Forgetting or evicting a note keeps its derivation rows, because its history rows
  still hold its text and erasure reaches them through those rows; erasing or retracting the
  source blanks the text of every history row of that note and then removes the derivation rows.
  History is bounded (20 rows per note, 1,000 per owner; 20 per chat skill, 200 per owner), and a
  note with no history left drops its derivation rows. `update` states who wrote the new text: a
  `model_from_message` update demotes the entry to the model's and needs its source. `render_notes`
  reports `has_model_written`; `chat_skill_index` reports `any_tainted` (skills store
  `written_in_tainted_turn`), so the turn that shows either can be marked tainted.
- **Chat skills** also take `derived_from` (`event:<id>`, at most 5) with the same erasure, and a
  procedure skill cannot take the name of a chat skill any more than the reverse.
- **Replies cite only tracked kinds.** `record_reply` refuses a `cited` kind other than `event`,
  `obligation`, `fact`, `note` and `reference`; `live_cited` fails closed on any other.
- **Button tokens** are `new_button_token(owner, intent_key, kind)`: deterministic, 32 URL-safe
  characters, so re-proposing the same notice gives the same payload hash. `find_by_button` takes
  the chat's connection and the time, looks only at delivered, unexpired, unredacted notices and
  answers `ambiguous` when two notices hold one token.
- **The system-under-test freeze is checked at the start of a run.** `john eval
  freeze-sut --out sut_freeze.json --model-digest <digest from ollama on the laptop>` writes it;
  `run --sut-freeze FILE --model-digest <digest>` holds the run against it before the first model
  call. Without a file a development run prints a warning and a promotion, pilot or final run is
  refused. `tests/policy/test_evaluation_closure.py` fails when a module the evaluation can reach
  gains a new import of a chat module (three edges exist today, listed in the test).
- **The freeze's digest is unkeyed.** `SutFreeze.content_hash` detects an accidental edit of the
  file and nothing more; whoever can write the file can recompute it. What protects a hidden split's
  freeze is where it lives (the custodian root), as for the case freeze.


## Token meter: counting tokens, not bytes (S0a; AD-30 section 4)

The admission guard and the chat-role renderers count estimated **tokens**, not bytes. Offline, no GPU: `tests/unit/test_tokens.py`, `test_token_calibration.py`, `test_token_meter_guard.py`, `test_token_meter_roles.py`, `test_token_meter_chat.py`, `test_token_meter_policy.py`, `test_token_doctor.py`, `test_token_probe.py`, `test_triage_selection_pinned.py` and `tests/integration/test_specialist_request_pin.py`.

- **Where.** The text rules are in `src/pa/core/tokens.py` (stdlib only, so skills and memory modules may import it) with the word table `core/token_words.py`. `src/pa/agents/tokens.py` adds whole requests (messages, tool calls, tool and output schemas, template overhead), `estimate_request` for Pydantic AI messages and tool definitions, and the calibration. `request_guard.py` counts the parsed wire body with it before transport and judges the provider's reply against it.
- **The bound.** Qwen's tokenizer is byte-level BPE, so a string never costs more tokens than it has UTF-8 bytes (after NFC, which makes a few characters longer: U+0344, the Devanagari nukta letters, Tibetan and musical symbols). Everything is charged at its byte length unless it is on a short safe list measured against the real Qwen3.5-4B and Qwen3-4B tokenizers: ASCII and Latin words (a bounded letter run of at most 24 letters with a vowel, no run of five consonants or vowels, plain case: `0.62 * letters + 0.5` tokens, one token for the 2,355 words of `token_words.py`, a single space before one free), and, once a string holds 24 of them, Cyrillic, Greek, Arabic, Hebrew, Thai, Devanagari, CJK ideographs, kana and Hangul at a per-character weight. Digits, newlines, punctuation, white space runs, hex, base64, IDs, camelCase, emoji, rare scripts, combining marks, bidirectional and control characters are all charged by their bytes.
- **Measured.** `tests/unit/token_fixtures/qwen_token_counts.json` holds 52 synthetic texts with their real counts from both tokenizers (offline, 1 November 2026; the tokenizer is not a dependency and not shipped). The estimate is at or above the real count for every one, and for every code point from U+0000 to U+10FFFF (single, tripled, in a word, after a space, before a newline) and several thousand random mixed strings in the dev harness. Prose of the Latin-script languages is charged about 2 times its real count, markdown and punctuation-heavy text about 2 times, non-Latin prose 1.4 to 3.3 times, and a long identifier or hex string about its bytes. A 10 KB plain-English prompt is admitted; 10 KB of markdown is about 5,200 to 6,200 estimated tokens.
- **Calibration.** After each call the guard compares `prompt_eval_count` with the estimate (`Calibration.observe`). A shortfall raises the factor of the safe-list class that carries it in memory at once, up to 2.0 (the template framing up to 1.5), and never past the class's byte count. The file `token_calibration.json` in the data folder changes only after three consistent shortfalls in a row (the smallest of the three is written) or when the owner adopts a probe report (`john probe tokens --apply-calibration`). The file is read with a 4 KiB cap, only if it is a regular file (no symlink, directory or pipe), with every parse error caught, and a counts-only warning when it is ignored. It is written inside the lock, fsynced before the rename and the temporary file never outlives the call. `john doctor` shows the stored factors (a warning when any is raised) and `john doctor --reset-calibration` deletes the file.
- **The silent cut.** A reply whose reported prompt is within 8 of 4,098 (`num_ctx / 2 + 2`) is refused as a cut **whatever the estimate was**: Ollama evaluated only the tail of a prompt above the window, so the request cost more than 8,192 tokens and the reply was written without its start. It also counts as a calibration event (lower bound 8,193) and in `usage_health()["suspected_cuts"]`. A reply over the input cap or over the window with its output is refused and counted in `over_budget`.
- **Looser than before.** Non-ASCII triage windows and other texts that the byte guard refused (three bytes for one CJK character that costs about 2.2 tokens) can now pass the wire guard. Triage itself still selects by the old byte rule, so what it fits and what it drops are unchanged (`test_triage_selection_pinned.py`); the guard is behind it and never refuses a request the byte guard admitted (`test_token_meter_guard.py`, and the specialist's recorded requests in `test_procedure_injection.py`). A request with NFC-expanding text is charged for the longer form, which can exceed its bytes plus framing and is still admitted when under the cap.
- **The frozen paths.** `ingest/triage_fit.py`, `ingest/triage.py`, `agents/runtime.py` and `agents/context_builder.py` keep the byte rule because evaluation conditions B0 to B3 and C0 run through them (AD-30 section 8). The policy test lists them and fails for a new bytes-as-tokens estimate anywhere else; the estimator has two homes, `core/tokens.py` and `agents/tokens.py`.
- **Not verified.** The template overheads (8 a message, 48 a request, 160 with tools, 12 a tool call) and whether a native output schema is part of Ollama's prompt are guesses until `john probe tokens` runs on the laptop (method: `docs/probes/tokens-method.md`). Calibration is the backstop for both.

## The John AI chat agent (D4.17b; AD-30)

Every free-text message of the owner, from Telegram or the `john` session, reaches one
Pydantic AI agent on the local model (`src/pa/agents/chat.py`). The model is an LLM with tools: it
decides whether to answer, read or change something. No regex, keyword list or phrase list looks at
what the owner or the model wrote; code checks argument types and ranges, the provenance of IDs, the
per-turn and per-day limits and the token budget.

Gone since D4.17c: the old planner, the plain-action and chat-tools modules, the intent and
slot roles, `RuntimeSeams.legacy_ask`, and the Telegram inbound step's small-talk table, approval
hint and language detector. A greeting, a thanks or "approve that" in Telegram is stored as a
question and answered by the agent; the only fixed text is for a structural refusal
(`channel/fallback_text.py`). `tests/policy/test_chat_boundaries.py` pins the removal: the old
modules and names must not exist anywhere under `src/pa`, and no module of the chat path or the
inbound question path may import `re`, `fnmatch` or `difflib` or hold a phrase list. The one
allowlist is the slash-command grammar (`owner_router`, `bare_commands`), whose every pattern must
start with `/`.

### What the model is given

- **The template** `src/pa/agents/templates/john.agent.md`: one persona, three principles, rules that
  each carry their reason. Read-only package data; its content hash is its prompt version and is
  pinned against the `CHAT` role card (`tests/unit/test_chat_template.py`). Change a word and the
  card must change in the same commit.
- **The context pack** (`chat_context.py`), built by code before the first call: the message's own
  time and a 14-day table (date, weekday, offset), the owner's `john.md` (their own file in the
  data folder, read each turn, never written by the model) and the notes John saved, each source
  with its state, the next 7 days of the agenda, the owner's own open tasks, the chat skill index,
  the recent chat, a retrieval coverage line and the calendar changes the owner's own turns left
  waiting. Every section ends in what it covers, so an absence is explicit. A section that does
  not fit is dropped whole with an `[omitted for room: ...]` marker.
- **What is only counted.** Text other people wrote is a count in the pack, never a body: messages
  and the facts derived from them, tasks extracted from messages ("3 more tasks came from
  messages; use search with scope tasks to read them") and proposals that came from John's
  preparation. Reading any of them takes `search`, which returns the text quoted inside a data
  fence with a marker that is random per turn, and taints the turn. The tool results of
  `calendar_read` and a text-call retry sit in the same fence.
- **What is rendered and does not taint.** The titles of the owner's own events in the agenda,
  and the notes John saved. An event another person organized, or one with guests, is in the
  agenda with its time and alias only: the line reads `(shared event: calendar_read shows its
  title)`. **History:** D4.17b rendered such titles untainted (the accepted risk below); review
  item H1 made rendering one taint the turn; since 10 November 2026 the pack does not render it
  at all, because one shared meeting in the week otherwise tainted every turn and switched off
  the task, memory, source and web tools. `calendar_read` shows the title and taints the turn,
  and moving or deleting such an event taints it too (`read_event_to_change`), so its preview
  and record line never reach a clean turn.
- **Short aliases** `E1`, `T2`, `N3` stand for events, tasks and notes. The model may act only on an
  alias the pack, a tool result or one of the last three live replies supplied. Anything else is
  `invalid_input`; there is no fuzzy matching.

### What the model may do

Eleven core tools (`chat_tools.py`): `calendar_read`, `calendar_create`, `calendar_move`,
`calendar_delete`, `task_create`, `task_update` (done, snooze, accept, dismiss), `search` (messages,
memory, sites, tasks), `memory` (update, forget), `source_set` (pause, resume), `skill` (view) and
`site_add`. Saving a note and writing a skill are no longer chat tools: a background pass keeps
what the owner states (D4.17h) and the skill learner drafts skills with an Undo (D4.17j), so the
"at most three memory entries" and `skill` write rules below describe D4.17b, not v1. A calendar
write by an owner turn runs directly; if the turn
read third-party text (`search`), or a delete or move touches an event with guests, it returns
`needs_confirmation` and the transport shows one Yes/No button. After every effect or edit code adds
one language-neutral line under the reply (`Added: ...`, `Saved: ...`, `Not done: <reason>`,
`Unknown: check Google Calendar · not retried`). Those lines are the record, and they survive a
failed or budget-exhausted turn.

A turn that read other people's text (`search`) changes nothing that outlasts it: `memory`,
`task_update`, `source_set` and a `skill` write are refused with `permission_denied`. A turn writes
at most three memory entries. Because a note can only be written in a clean turn, a note the model
saved does not taint the later turns that show it, so one saved preference does not make every
calendar write ask for a tap. The `search` taint also keeps any calendar write behind a tap.

After an `unknown` outcome (the calendar may or may not have taken a write) every `calendar_*` tool
is blocked for the rest of the turn, so the same call is not sent again. The `Unknown: check Google
Calendar` line is the record.

The agent side never holds a confirmation token. `ConfirmationRequest` (one type, in
`channel/confirmations.py`) is the action ID and nothing else; the transport reads the stored
action, shows the preview that was stored with it and mints the one-use token itself ("Confirmations
reach the transport" below).

### The accepted risk

**Superseded for invites (review item H1 and the 10 November 2026 amendment, see "What the
model is given").** As decided on 1 November: invite titles rendered in the agenda without tainting the turn, and the model could
write a note in a clean turn. So an invite titled with an instruction could steer a note that turn writes (at most
three, each one statement, each one forgettable by asking John, and a note can only be written in a
turn that read no message or page). Rodrigo decided on 1 November 2026 that this is accepted: no
NSA project. Recorded in AD-30 section 11, item 10.

### Budgets (S0a meter, measured offline)

| Part | Budget | Measured |
|---|---|---|
| Template | at most 400 tokens | 390 |
| Core tool schemas | at most 2,000 | 1,997 |
| Context pack | at most 2,400 | 1,370 with 30 events and 12 notes (the agenda stops at its 365-token share) |
| Left for tool results | at least 1,000 | 1,357 with a full 2,400-token pack |

`tests/unit/test_chat_budgets.py` fails when any of these grows past its limit. The meter is
conservative; `john probe tokens` calibrates it on the laptop.

### Checking tool calling on the laptop

`uv run john probe tools --out docs/probes` (integration owner, GPU) measures, on synthetic prompts,
how often a request that needs a tool comes back as a structured call on Ollama's `/v1` route
compared with the native `/api/chat`, whether `reasoning_effort: "none"` turns thinking off and
whether `parallel_tool_calls: false` is honoured. `tests/local/test_chat_local.py` is the real-model
suite for the agent itself (reliability, six reply languages, a no-guess set, false "done" claims,
date accuracy); run it with `uv run pytest -m local_model tests/local/test_chat_local.py`.

### Known limits

The first real-model run of the whole chat path is still the laptop's (`john probe tools`, `pytest -m
local_model tests/local/test_chat_local.py`). Nothing in this section has run against a live
Telegram bot.

## Wiring the chat agent to the buttons (D4.17d; AD-30 5.2 and 12.2)

### Confirmations reach the transport

A calendar write that needs the owner (a turn that read third-party text, or an event with guests)
ends the model's turn with `needs_confirmation` and a `ConfirmationRequest`. One request, one
token, one path on each surface:

- **Telegram.** After the reply is delivered the supervisor hands each request to
  `TelegramConfirmations.present`: one notice with the stored preview, a Confirm and a Cancel
  button. The Confirm token is the one `ApprovalService.issue_confirmation` mints there, and
  nowhere else (the agent tools never mint one). A tap is handled by the channel's tap handler:
  it consumes the token, dispatches once through the outbox and tells the owner the code-written
  line (`Added: ...`). A second tap, a stranger's tap, an expired or reused token changes nothing
  and is answered with a cross. If the notice cannot be shown, the owner gets `Not done: <reason>`
  as a message of its own.
- **The terminal.** `CliAsk.confirm_pending` puts each request as a `y/N` prompt (the letter and
  words follow the OS language) after the session has printed the reply, and returns the line
  that says what became of it. Without a terminal it prints `Not done: needs confirmation` with
  the `john` command to run.
- The supervisor's outbox step still redacts a confirmation notice whose confirmation ended (a
  tap, a cancel, an expiry) and the notices nobody tapped: `ActionService.redact_ended_confirmation_notices`.

The language of the code-written fallback text comes from the transport: Telegram's `language_code`
of the question (kept in memory by message ID; `TelegramChannel.language_of` feeds
`Supervisor.language_for`) and, in the terminal, `cli_language()` (the locale module, then the POSIX
variables, then the Windows user locale). There is one locale reader.

### Flight options in chat, and progressive disclosure

The core tools are 1,997 of the 2,000 tokens of schema the chat profile allows, so the flight tools
are not among them. `src/pa/agents/templates/skills/flight-search/SKILL.md` is a skill that ships
with John AI (read-only package data, `pa.agents.shipped_skills`). The pack lists its index line
(`flight-search: Use when the owner wants flight options to a place on a date`), and
`skill` with action `view` and the name `flight-search` shows its text and adds `flight_search` and
`offers` to the request for the rest of that turn. Nothing looks at the owner's words to decide: the
model reads the index line and chooses. A tool called without its skill read is refused, a model
cannot write a skill that takes a shipped name, and a text-call fallback never runs a skill tool
whose skill was not read.

- `flight_search(destination, date[, return_date])` notes the request as a task, titled `Find
  flights to <place>` and due the outbound day, which is what the preparation step recognises. A
  place the preparation has no airport for, a past date and a return before the outbound day are
  refused with `invalid_input` and a `Not done:` line. The owner-task path has no place for a
  return date, so the tool says the search is outbound only. The whole of this is one function,
  `create_flight_task` in `chat_flights.py`: D6.8 replaces that function with typed slots and
  nothing else in the tools changes.
- `offers(task)` reads the stored preparation of one of the owner's tasks (`T1` from the pack).
  The options are observed web data: typed fields only, the provider reduced to letters, digits and
  spaces, inside the turn's random data fence, and reading them taints the turn. The pack shows a
  count and the aliases (`Prepared results ready: 1 (T2).`), never an option. Neither tool books or
  pays; no tool does.

Measured with the S0a meter (`tests/unit/test_chat_budgets.py` pins each number):

| Part | Measured | Limit |
|---|---|---|
| Core tool schemas (always in the request) | 1,997 | 2,000 |
| Index line of the flight skill (in the pack) | 30 | the pack's skills share, 160 |
| Flight skill, once read: two tool schemas | 322 | |
| Flight skill, once read: its text and the `Tools now available` line | 238 | |
| Flight skill, once read, in total | 560 | 600 |
| Left for the owner's message and tool results, full 2,400-token pack, skill read | 797 | at least 700 |

### One-tap proposals from John AI itself (AD-30 12.2)

A calendar move that John AI itself proposes (the preparation's schedule repair; the specialist and
the worker's proposals use the same call) is an `exact` action. The owner now gets two messages:
the approval request with the typed `/approve <id> <hash> <code>` line, which works as before, and
one notice with a Confirm and a Cancel button. `ApprovalService.issue_proposal_button` mints the
button's one-use token; the server-side row binds it to the action ID and the payload hash (the
nonce is stored only as a hash, so the token takes its place as the secret the owner holds). A tap
on Confirm is the exact owner approval: the same `approval_decisions` row the typed line writes,
with the payload hash and a provider message ID that starts `button:` instead of the owner's
message, and the action goes `ready` in the same transaction. The tap handler then dispatches once
and, as `dispatch_approved` does, closes the task on the verified receipt. Cancel is the typed
`/deny`: remembered for good (H-11), not for ten minutes as a No to a chat write is. A wrong
sender, a wrong chat or chat type, a reused token and an expired token change nothing; a tap after
the typed approve (or the typed line after a tap) finds the action no longer waiting, is answered
with a cross and sends nothing. The proposal's origin, its mode, the canonical payload hash and the
receipts are unchanged; the evaluated pipeline still proposes `exact` actions and never sees a
token.

### `john run` proposes calendar moves

`PA_PROPOSE_CALENDAR_MOVES` (default true, personal mode only) gives the preparation step the
planner that turns a computed schedule repair into a move (`pa.ops.move_planner`). The planner
finds the owner's one active calendar connection each time a preparation finishes, so a calendar
connected after start-up is used from then on; with none, or with two, nothing is proposed. The
move waits for the owner as above. Set it to `false` to keep preparing tasks without ever
proposing a calendar change by itself. Fixture mode never proposes one.

## Web search when the owner asks (D5.8; AD-30 6)

The chat agent has two more tools, `web_search(query)` and `web_read(n)`, behind the shipped
`web-search` skill (`src/pa/agents/templates/skills/web-search/SKILL.md`). Code: the client
`pa.connectors.tavily`, the query guard, hit table and service `pa.web.search`, the tools
`pa.agents.chat_web`. Setup: `john onboard web` (hidden prompt, keyring entry `tavily_api_key`);
`john status` shows the "Web search" line; `PA_WEB_SEARCH=off`, `PA_WEB_SEARCH_PER_HOUR` (5) and
`PA_WEB_SEARCH_PER_DAY` (20) are the settings.

- **One host, no retries.** `https://api.tavily.com/search`, a constant of the client. `POST`,
  bearer key, `search_depth=basic`, `max_results=5`, `include_answer=false`. Timeout 10 s, answer
  capped at 256 KiB, no redirect, no proxy from the environment, no retry anywhere. Each failure
  has its own reason (`TavilyFailure`): 401/403 unauthorized, 429/432/433 `rate_limited`, 5xx
  server, 400 and other statuses rejected, timeout, network, content coding, oversize, malformed.
  All but the rate limit and the rejected request are `source_unavailable`; messages are fixed text
  with no key, query or body. Request and response shape checked against the Tavily REST reference
  through context7 on 2 Nov 2026 (the reference carries no version number).
- **The query guard** (`scrub_query`) strips e-mail addresses, IBANs and digit runs of seven or
  more (phone and card numbers; a date such as 2026-10-30 stays), cuts at 200 characters and
  refuses a query with nothing left (`invalid_input`). It is a data-loss guard on shapes, not
  language routing: it is the one regular-expression module of the path and is allowlisted as such
  in `tests/policy/test_web_search_boundaries.py`. It cannot find a name or an address; the skill
  text tells the model to leave them out and the reply carries `Searched: <query>`.
- **No URL reaches the model.** Hits are numbered 1 to 5 with title, host and a 240-character
  snippet inside the turn's data fence; their addresses stay in `TurnState.web_hits`. `web_read(n)`
  accepts a number of this turn's table only (`invalid_input` otherwise), reads robots.txt and the
  page through the D5.7 crawler limited to one page (public addresses, address pinning, in-host
  redirects only, 1.5 MB, text extraction, 2,000 characters).
- **Taint and limits.** A search with hits, and a read, taint the turn. Per turn: 2 searches and 2
  reads (`budget_exhausted`); per owner: 5 an hour and 20 a day (`rate_limited`), counted when the
  call is made and kept in memory. They are soft limits: a restart of `john run` resets both counts. Nothing is
  written to memory, facts or an index.
- **Refused before sending (fix round, 2 Nov).** `web_search` is `permission_denied` when anything
  but a web result tainted the turn (`TurnState.tainted_beyond_web`; a replayed earlier reply from a tainted turn counts too,
  so a web search in the turn after a searched one is refused while that reply is in the pack). It is also `permission_denied` when the query holds a run of 20
  or more characters (after NFKC, casefolding, whitespace collapsing) found in the context pack or
  in the results of other tools and not in the owner's own message (`check_overlap`).
- **Gating.** The tools are in the request only after `skill view web-search` and only while a key
  is stored and the setting is on; the context pack's index line then reads `not set up` with the
  fix, or `turned off by PA_WEB_SEARCH=off`. The line follows the keyring at each turn.

Measured (S0a meter, `tests/unit/test_chat_budgets.py`):

| Item | Tokens | Limit |
|---|---|---|
| Core tool schemas (unchanged) | 2,000 | 2,000 |
| `web_search` and `web_read` schemas, once the skill is read | 262 | |
| Skill text, as `skill view` returns it | 318 | |
| Web skill, once read, in total | 580 | 600 |
| Index line | 21 | |
| Left for the owner's message and tool results, full 2,250-token pack, web skill read | 715 | at least 700 |

Limits: no live Tavily call has been made (tests use `httpx.MockTransport`); the key shape is
checked, not the key; the owner's hourly and daily counters are per process; a query is not checked
against the owner's contact names or against text copied from personal data (AD-30 6 names only the
stripping).

## The Tools area (D11.7a, D11.7b)

One set of entries (`src/pa/ops/tools_catalog.py`) feeds every channel; the words come from
`src/pa/channel/tools_text.py` (English and Portuguese in Telegram, English in the terminal).

- `/tools` (Telegram, the `john` session) or `john tools`: sources, the web, skills and MCP
  servers on one screen. In Telegram it carries one button per page; a tap shows that page.
- `/sources`, `/sources <source>`, `/sources test <source>`, `/mcp [server]`; in the shell
  `john sources show|test|connect|disconnect` and `john mcp`. `test` reads the first page and
  counts it; nothing is stored. `connect` in a chat is a fixed reply that names the local command.
- `/sources disconnect <source>` asks with Yes and No buttons whose token is a one-use code bound
  to the owner, the chat and the request (ten minutes, five wrong codes lock it). The typed
  `/sources confirm <code>` works for the same entry. Disconnect is the existing revoke: jobs are
  cancelled and the generation moves on; what was read stays on the computer, unused. The Google
  sign-in is removed only after both Google sources are disconnected and you said yes.
- The Telegram menu is `/tasks /status /tools /new /help`; every other command still works typed.

## Bulk and marketing mail filter (D3.x, Gmail)

Owner requirement (8 Nov 2026): mail from social media apps, shops and the like is useless and is
filtered. Offline, against the fake Gmail API (`tests/unit/test_gmail_filter.py`,
`tests/contract/test_gmail_bulk_filter.py`, `tests/contract/test_gmail_bulk_http.py`,
`tests/integration/test_gmail_bulk_filter.py`); not run against a live mailbox.

- **The gate** (`pa.connectors.gmail_filter`, applied in `GmailAdapter._staged_added`, so a rebuild,
  an incremental read and a label re-add agree). A message is left out when a header says it is
  bulk, by presence or by a value from a closed set; code never reads a subject or a body for this.

  | Signal | Why it is safe |
  |---|---|
  | `List-Id` present | RFC 2919; list software only |
  | `Precedence: bulk`, `list`, `junk` | RFC 2076 list and mass-mailer marker; any other value passes |
  | `Auto-Submitted` other than `no` | RFC 3834; a human message is `no` or has no header |

  **Not signals (owner decision, "careful"):** `List-Unsubscribe` alone and
  `X-Auto-Response-Suppress`. Airline bookings, bank notices and calendar invites often carry them,
  so a message with only those is read. Shop and app notifications that get through are blocked with
  `exclude-sender`.

  The owner's own mail is exempt only when From is the mailbox **and** Gmail labels it `SENT` (the
  test that makes a message owner-authored); an inbound message that writes the owner's address in
  From is a spoof and is filtered like any other. One reason per message, in the order of the
  table, so the counters add up. `recheck-mail` calls the same `classify_bulk`, so the stored-mail
  re-check and the adapter cannot disagree (`test_the_recheck_and_the_adapter_apply_the_same_rule`).
- **What is kept.** Nothing of the message: no event, no body, no quarantine row. A counter per
  reason and per Brussels day in `<data dir>\gmail\filtered-mail.json` (14 days kept). A page read
  again after a failure counts its filtered messages again (the counter is "decisions made").
- **The owner's list.** `<data dir>\gmail\excluded-senders.json`: exact addresses and `@domain`
  entries, NFKC and lower case, the domain as punycode (so `@bücher.example` and
  `@xn--bcher-kva.example` are one entry); a domain entry does not cover subdomains. Written only
  by the owner's typed commands: `john sources exclude-sender|include-sender <entry>` and
  `john sources senders`, and the same three in the control chat as `/sources exclude-sender ...`
  (one router grammar, one `ToolsService`, so the replies are identical). The service refuses any
  channel but the CLI and the owner chat; a forwarded, quoted or edited message never reaches it;
  there is no model tool. The adapter re-reads the file when its stamp changes. **Fail closed:** a
  file that exists but cannot be read stops the Gmail read (`source_unavailable`, nothing staged)
  until it is fixed.
- **Stored mail from a newly excluded sender** is retracted through the existing path
  (`pa.ingest.retraction`): a DELETE revision `filtered:excluded_sender` is stored for the message,
  which hides it from windows, retrieval and context, cancels its pending triage job and moves an
  obligation that cites it to `waiting_user` (`source_retracted`); then `erase_event_body` removes
  the text. The owner's own sent mail is never touched. Including the sender again does not restore
  anything.
- **Mail stored before the filter: `john sources recheck-mail`** (choice (a), no migration). Headers
  were not stored, so the command asks Gmail for them again (`messages.get`, `format=metadata`,
  only `From` and the three gate headers; no body) for each stored, current, not retracted message
  whose triage has not reached a final state, one call at a time at 10 a second, and retracts the
  bulk ones as above (`filtered:<reason>`). Cost: one call (5 quota units) per such message, at most
  one per stored message, so about 609 calls (about a minute) for the mailbox that motivated it,
  fewer after triage ran. Safe to repeat: a retracted message is no longer selected. On a rate
  limit it stops and says so; run it again later. It is a shell command only (it calls Gmail), so a
  chat message never starts it.
- **Coverage is stated.** `john status` shows `bulk mail filtered (N today)` and `N senders
  excluded` on the Gmail row (the per-reason counts in the verbose row), and `/sources gmail` and
  `john sources show gmail` end with `Bulk mail filtered today: N (reason n, ...). Excluded senders:
  N.`
- **To undo.** `john sources include-sender <entry>` reads the sender again from now on. A message
  filtered by header has no undo: it was never stored, and a message that was retracted stays
  retracted. There is no switch that turns the header gate off; mail that matters and carries list
  headers (a booking sent through a mailing system) is the known risk, and the remedy is to forward
  it to yourself (the forwarded copy has no list headers, and it is from your own address).
- **Not verified:** whether real Calendar invitations, booking confirmations or bank notices carry
  `List-Id`, `Precedence: bulk` or `Auto-Submitted` and are therefore filtered; the live `format=metadata`
  call. Run a first `john run` on the owner's mailbox and read the counters before relying on it.
- **Review fixes.**
  - A retraction is two transactions (the `filtered:` DELETE, then the body erasure). Both
    `retract_sender` and `recheck-mail` first run `finish_erasures`, which erases the body of any
    Gmail message already retracted by a `filtered:` DELETE whose text is still stored, so a crash
    between the two steps is repaired by the next run.
  - The re-check skips a headers answer whose ID is not the stored message's.
  - Every occurrence of `List-Id`, `Precedence` and `Auto-Submitted` counts, so a repeated header
    cannot hide behind a harmless first copy.
  - The sender list is written to a uniquely named temp file, flushed, and replaced atomically,
    under an exclusive lock file (`excluded-senders.json.lock`; waits at most 5 s, a lock older than
    30 s is a crashed holder's). A file that cannot be read is named in the message: edit or delete
    `gmail\excluded-senders.json` in the data folder.
  - `exclude-sender` says when Gmail connections are paused or disconnected: the store refuses
    writes for them, so mail already stored from them is left as it is.
  - `john sources recheck-mail` turns a typed failure into its one-line message and exit code 1.

## Troubleshooting v1

The few problems an owner meets first, each with its one next step. Longer tables are in
`docs/setup.md` section 9.

| You see | Do this |
|---|---|
| Google sign-in expired or revoked (a Testing-mode sign-in lasts about 7 days) | Stop `john run`, run `john google consent`, then `john run` again. |
| Gmail rate limited | Wait. John AI paces and backs off by itself; `john status` shows the reason and when it tries again. |
| `model_unavailable` | Restart Ollama (quit it from the tray and start it again), then ask again. Ollama 0.40.15 does this now and then. |
| A long email is cut | Expected: the model reads at most what fits its context, and the rest is not read. |
| John AI drafts workflows you do not want, or none you do | `/skills learning off` stops the drafting (skills already on stay on); `/skills learning on` starts it again. You still switch each workflow on yourself. |

## The John AI app: port and sign-in (AD-36, APP-1)

`john run` starts one extra task, a web server bound to `127.0.0.1` on `PA_APP_PORT` (default 8765;
`PA_APP_ENABLED=false` opens nothing). It serves the built app from `src/pa/appserver/static/` and a
read-only JSON API under `/api/v1` (contract: `docs/slices/APP-api-v1.md`). It runs in the supervisor's
process, so it reads the same store; it calls no model and writes nothing except its own session.

- **The port.** Loopback only: another device on the Wi-Fi is refused by the bind itself. The one
  exception is a paired phone (AD-39): while a phone is paired or a pairing code is waiting, John AI
  also listens on the computer's private home-network address, and every change from the phone is
  signed (owner steps in `docs/setup.md`, "Your phone, on your home Wi-Fi"). If the port
  is taken, `john status` shows `app: port 8765 in use` and the other loops keep running; pick another
  port with `PA_APP_PORT` and restart. A stop (Ctrl-C, SIGTERM, Ctrl-Break) closes it within the
  shutdown grace.
- **Signing in.** `john run` writes `app/listening.json` (port, pid, time) in the data folder once its
  socket is bound and removes it on stop. `john app` refuses unless that file names a live process
  that holds the instance lock and the configured port; then it writes the SHA-256 of a fresh code
  and its expiry (two minutes) to `app/login.json`, owner-only, under the OS lock, and opens
  `http://127.0.0.1:<port>/#login=<code>` in an Edge app window. The code sits after the `#`, which a
  browser never sends, so it is in no request line and no log. When Edge is not in its standard
  folder, `john app` prints the link and exits 0; it never asks the default browser (the `BROWSER`
  variable would choose the program). The page posts the code once to `POST /api/v1/session`; the
  server compares hashes in constant time, deletes the code and answers
  `200 {"schema": 1, "token": ...}`. There is no cookie: a browser sends a cookie to every port on
  `127.0.0.1`, so another local server could receive it. The app keeps the token in `localStorage`
  (scoped to its own origin) and sends it as `Authorization: Bearer` on every call. A wrong code
  never spends the real one; nothing counts wrong codes (a lockout would only let a local program
  deny you the sign-in, and the code is 256 bits). Tokens live in memory (a restart of `john run`
  signs the browser out) for 30 days from last use and 90 days in all.
- **Every request** must name the loopback address in `Host` (else 421), pass the origin rule (an
  `Origin` of this app's own address and a `Sec-Fetch-Site` of `same-origin` or `none`, else 403),
  carry the bearer token for `/api` (else 401), and gets no CORS. Responses carry a strict
  Content-Security-Policy, `X-Frame-Options: DENY`, `nosniff` and `Referrer-Policy: no-referrer`;
  `/api` responses are `no-store`. Nothing logs a code, a token, a title or a request.
- **Limits.** The server accepts at most 64 connections at once (`limit_concurrency`) and caps an
  unfinished request head at 16,384 bytes (`h11_max_incomplete_event_size`, so uvicorn runs its h11
  parser). A half-open connection is bounded only by these two limits and by uvicorn's 5-second
  keep-alive; there is no per-client limit, because every client is this computer.
- **Known and accepted.** While the link is open, the code is visible in the Windows process list
  (the Edge command line) for at most two minutes and works once. The Edge app window uses your
  default Edge profile. A complete request head larger than 16 KiB sent in one packet is not
  refused by the parser; only an unfinished one is.

## Watched sites: the live browser (AD-42, BROWSER-1/2, AUDIT-SEC)

Owner steps are in `docs/setup.md` 7.6. What the code guarantees (`pa.browser.driver`,
`pa.browser.sites`):

- **Edge runs sandboxed.** Every launch of the installed Edge (the watched read and the headed
  sign-in window) passes `chromium_sandbox=True`, because Playwright otherwise adds
  `--no-sandbox`. A launch that fails, a refused sandbox included, is `source_unavailable` and is
  never retried without the sandbox (`tests/policy/test_browser_sandbox.py`).
- **One browser job at a time, with a bounded wait.** The watch, the app's setup jobs and the chat
  share one lock; a wait gives up after 5 s with `source_unavailable` "browser busy, try again", so
  a sign-in window (up to 600 s) cannot hold up stop or restart. The watch tries again next period.
- **Site text is quoted.** `site_read` wraps each title and course in `untrusted()`, and a site item
  whose title or course holds format, private-use or unassigned characters (Cf, Co, Cn) is refused
  (`site_unreadable`) instead of becoming a task title.
- **Removal deletes the profile first.** Removing a site takes the browser lock and deletes its
  profile folder before its connection and row; a folder that cannot be deleted keeps the row, so
  the removal can be retried. At start-up, profile folders whose site row is gone are swept.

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

No live source adapter (WhatsApp, Gmail, Calendar, Leho, bank), no real owner-channel transport,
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

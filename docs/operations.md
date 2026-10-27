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
- **Page text is data, and is checked before it is used.** A test ID, class, id, label or button name that looks like a link or host (including internationalised hosts and decomposed spellings) is never stored as a locator and never shown to the labeller; an element carrying such an attribute is not offered. Each refusal is counted in `locators_flagged` on the trace. `pa workflow show` quotes every locator value, caps it at 40 characters and labels it `[page text]`.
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
- **Commands.** `pa workflow list|show|approve|retire --db <file> --owner <id>`. `show <id>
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

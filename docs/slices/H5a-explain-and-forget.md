# Slice H5a — explain and forget: where memory came from, what a forget reaches

## Brief

| Field | Value |
|---|---|
| Package / tasks | [AD-38](../decisions/AD-38-one-harness-three-interfaces.md) section 3 row H5a, and section 2 row "Forgetting" ("with H5, a per-store preview before it runs and a read-back after"). Rules: [AD-31](../decisions/AD-31-whatsapp-process-then-forget.md) section 4 and clarification items 4 and 5 (section 5 corrected 25 Nov), [AD-30](../decisions/AD-30-john-ai-chat-agent.md) section 5.1 and the D11.12 memory view. Builds on MEM-1 (recall lanes and their erasure) and DR1a-2 (`chat_erasable_obligations`, migration 040). Deep review 18 Nov ([deep-review-2026-11-18.md](../delivery/deep-review-2026-11-18.md)) section 4.4: F23, F24, F27, F28 and the open audits #27 to #30 ([audit-2026-11-09.md](../delivery/audit-2026-11-09.md) "Privacy and erasure"); section 5 item 2 ("a forget preview would have shown all three") |
| Human owner / reviewer | Rodrigo (integration owner) for part A; three-layer review plus security review (erasure, owner scope, what a preview may show) for parts B and C (AD-38 section 3: H5a gets a security review) |
| Base commit | Brief written on `9c104af` (`integration/teacher-improvements`). Line numbers below are from `9c104af`. The integration tip is now `b1156a2` (H0): it moves `src/pa/memory/conversation.py` by +15 lines after `:107` (`forget_all` is `:932` there) and adds `OwnerInterface`, `APP_CHAT_ID` and `interface_of`, which part B uses |
| Branch | part A: an integration-owner commit; part B: `slice/h5a-explain-and-forget`; part C: `slice/h5a-forget-commands` |
| Merge order | part A, then part B; part C after TV2-a merges and after part B. Migration number 041 is reserved for part A |
| Mode | fixture only. Synthetic data in temporary databases; no live account, no model call, no GPU |

**How to read [decision].** Each owner choice is marked **[decision]** with a recommendation. The
slices implement the recommendation unless the integration owner records another choice in this
brief before part A. Choices the orchestrator already made are marked **decided**.

**What this adds, in one line:** before any forget runs, John says how many rows of each store it
will reach and what it cannot reach, counted with the same selections the erasure uses; after it
runs, John reads those rows back and says what is left and why; and every memory item names where
it came from.

**Why (verified on `9c104af`):**

- **Forget is blind today.** `/forget chat` answers a fixed text (`FORGET_ASK_TEXT`,
  `src/pa/channel/conversation_text.py:11-14`) and, after `/forget chat confirm`, a fixed "Done"
  (`FORGOT_TEXT`, `:15`), from `ConversationCommands.handle` (`src/pa/channel/commands.py:359-382`).
  `/memory forget <id>` acts at once (`src/pa/ops/memory_view.py:167-171`).
  `john sources exclude <chat> --forget` erases at once (`src/pa/web/cli.py:79`, `:208-233`).
  None of them says what was reached.
- **The erasure fans out by trigger, more widely than the owner can see.** One erased event fires
  17 triggers declared `AFTER UPDATE OF retention ON source_events` (counted in a freshly migrated
  schema), plus `retrieval_event_update` (005), and those cascade through 2 `owner_notes` delete
  triggers, 2 `obligation_redactions` insert triggers and 3 `fact_changes.erased` triggers (the
  store table below). The deep review's F1, F23 and F24 are this pattern: chat-wide or citation-wide selections
  reach records the owner did not mean to forget.
- **`_erase_group` also clears two owner-wide stores on every erasure**: every `observation` chunk
  and every `workflow_step_snapshots` row of the owner (`src/pa/db/retention.py:492-497`).
- **Half-way failures are reported as failures of the whole.** `forget_all` erases one event per
  writer transaction, each with a checkpoint (`src/pa/memory/conversation.py:940-941`; audit #30,
  "one checkpoint per message"). A failure at message k leaves 1..k-1 erased, and the owner gets
  only the refusal sentence of the category (`src/pa/channel/inbound.py:548-557`).
- **The terminal's `/forget chat` writes no deletion-manifest line at once.** The terminal opens
  its store without the manifest (`src/pa/ops/memory_view.py:147-149`), and `erase_event_body`
  writes lines only when one is attached (`src/pa/db/retention.py:124-129`); `reconcile_manifest`
  rebuilds them at the next open (`src/pa/ops/deletion_manifest.py:1174`). A preview must say which
  case applies.
- **Backups keep erased text** (audit #27): `BACKUP_KEEP = 7` (`src/pa/ops/backup.py:82`), scheduled
  every 24 h by default (`src/pa/ops/config.py:186-187`). A restore reapplies the manifest, but the
  backup files on disk hold the text until they are pruned.
- **Memory items do not say where they came from.** `_label` (`src/pa/ops/memory_view.py:97-104`)
  writes "from your message <date>" for any note with a source, using the note's `created_at`, not
  the source's date, and assuming the source is the owner's. Digest lines appear only as counts by
  kind (`:234-248`). The app's `facts` field is those digest counts
  (`src/pa/appserver/views.py:466-470`).
- **The binding reply limit is 1,500 characters, not 4,096.** `_reply` clips every Telegram reply to
  `MAX_REPLY_CHARS = 1500` (`src/pa/channel/inbound.py:118`, `:630`) under the 2,000-character
  payload cap; Telegram's 4,096 units (`src/pa/channel/telegram.py:233`) is only the adapter's last
  guard. `clip_reply` keeps the first lines and cuts the tail with "+N more lines, send /tasks"
  (`:720-746`), so a long preview would lose its last line, the confirm line.

**Goal (one sentence):** every memory item the memory view shows names its sources without
showing any source text, and every owner forget (chat, chat-of-a-source, connection, note) is
preceded by a counts-only, owner-scoped, read-only per-store dry run computed in one read
transaction from the same selections the erasure uses, and followed by a read-back that proves each
store reached its erased state or says what is left and why.

### What an erasure reaches today (the trace)

`T` is the set of events one owner act marks erased. `erase_event_body`
(`src/pa/db/retention.py:73-130`) marks, in one writer transaction, the provider object's group
(`_erase_group`, `:453-512`: every retained revision, select `:464-468`, update `:469-479`) and the
group of every research event staged for the obligations the event reaches (`_staged_research_of`,
`:427-450`, called at `:103`, erased at `:107-119`). The scopes:

| Owner act | Entry point | How `T` is chosen | Extra code-held sweeps |
|---|---|---|---|
| `/forget chat confirm` | `ConversationCommands.handle` → `OwnerProfile.forget_chat` (`src/pa/memory/owner_profile.py:462-492`) → `ConversationLog.forget_all` (`src/pa/memory/conversation.py:917-946`) | retained events whose `provider_id` starts with `owner_command:chat:` (`:926-939`), each through `erase_event_body` | `DELETE FROM conversation_turns` (`:942-945`); profile pages `owner-profile[-n]` erased (`owner_profile.py:472-476`); `owner_answer` actions not `dispatching` cancelled and redacted (`:482-490`); checkpoint |
| `john sources exclude <chat> --forget` | `src/pa/web/cli.py:208-233` → `erase_chat` (`src/pa/db/retention.py:133-158`) | retained events of `(connection, resource)` (`:142-150`), per WhatsApp connection | none |
| `/memory forget <id>` | `MemoryView._act` → `OwnerNotes.forget` (`src/pa/memory/notes.py:507-571`) | none: one note | manifest lines first (`:534-538`), then delete and history scrub (`:554-570`) |
| Forget a connection | `ConnectionRepository.set_connection_state(..., FORGOTTEN)` (`src/pa/db/repositories.py:186-302`) | every event of the connection, by trigger 010 `forget_connection_sources` (`010_erasure_derivatives.sql:45`); the six `forget_connection_*` triggers (004, 007, 010, 013, 016, 018) and, through the generation bump, 013 `sync_generation_moved` and 020 `cancel_actions_on_connection_change` | `web_sites`, `workflow`/`observation`/`reference` chunks, step snapshots (`repositories.py:261-279`); manifest connection lines (`:285-301`). No `_staged_research_of`, no per-event `erase_event_body`. No owner command reaches it today: only `reapply_deletions` calls it (`deletion_manifest.py:1277`) |

Per store, for an event set `T` (the latest trigger versions; migration files under
`src/pa/db/migrations/`):

| # | Store | What the erasure does | Where the selection lives |
|---|---|---|---|
| 1 | source events | marked `erased` | `_erase_group` (Python) |
| 2 | message texts (`source_bodies`) | deleted unless another retained event of the owner shares the hash | `retention.py:499-511` (Python) |
| 3 | quarantine rows | deleted | `retention.py:484-488` (Python) and 018 `erase_quarantine_rows` (`:73`) |
| 4 | observation chunks, step snapshots | every row of the owner | `retention.py:492-497` (Python) |
| 5 | personal chunks, their FTS rows, vectors | deleted by event; FTS by trigger; vectors by cascade | 016 `erase_event_chunks` (`:84`), FTS delete (026 `:106`), `chunk_vectors` FK (026 `:119-120`) |
| 6 | evidence index (`retrieval_documents`) | row of the event's seq deleted | 005 `retrieval_event_update` (`:59`) |
| 7 | conversation turns, replies, turn index | owner turn deleted; reply by FK cascade; FTS by trigger | 025 `erase_conversation_turns` (`:67`), `conversation_turns_fts_delete` (`:59`) |
| 8 | facts | payload nulled, `erased = 1`, through `fact_supports` | 004 `erase_memory_payloads` (`:91`) |
| 9 | aliases | deleted through `alias_sources` | 004 (`:100-104`) |
| 10 | notes, profile lines, digest lines | deleted when **any one** source is in `T`; history text scrubbed; `erase` row | 030 `erase_owner_notes_on_event_erasure` (`:83`) |
| 11 | chat skills | deleted through derivations | 029 `erase_chat_skills_on_event_erasure` (`:473`) |
| 12 | personal skill pointers | suspended through `skill_version_support` | 012 `erase_skill_derivatives` (`:168`) |
| 13 | obligations | title, due label and next action redacted: chat-wide `source` rows plus any row that cites the event; a redaction row | 040 `erase_obligation_and_run_text` (`:53`), `record_obligation_redaction` (`:85`), view `chat_erasable_obligations` (`:43`) |
| 14 | custom step labels | relabelled | 040 `erase_obligation_step_labels` (`:141`) |
| 15 | cached run outputs | nulled for the windows of the chat | 040 `erase_obligation_and_run_text`, second statement (`:77-82`) |
| 16 | memory index entries | `fact:` entries of erased facts; `obligation:` entries whose title changes | 026 `erase_memory_chunks_fact_erased` (`:162`), `_obligation_title` (`:189`) |
| 17 | memory pages | erased when a source is in `T` and **no other eligible source** remains | 007 `erase_memory_pages` (`:65`) |
| 18 | stored replies | blanked when `cited_json` holds `event:`, `note:`, `fact:` or `obligation:` of a reached row | 025 (`:84`, `:119`, `:137`), 030 `erase_cited_replies_on_note_removal` (`:46`) |
| 19 | task actions | cancelled if unsent, redacted, when their evidence cites the event or their obligation is reached | 040 `erase_action_payloads` (`:108`) |
| 20 | unsent notices | every unsent `owner_answer` when **any** reply cites a reached row (F24: the condition never names the action); every unsent `owner_reply` (039, five triggers) and `briefing`/`briefing_item` (032 `:22`) on **any** erasure | the `UPDATE actions` of 025 (`:86`, `:103`, `:121`, `:139`) and 030 (`:47`); 032 (`:22`); 039 (`:27`, `:39`, `:49`, `:60`, `:71`) |
| 21 | staged sync copies | deleted by identity | 024 `erase_staged_copies` (`:14`) |
| 22 | calendar slots | deleted by event | 023 `erase_calendar_slots` (`:62`) |
| 23 | deletion manifest | one identity per `(connection, provider_id, revision)`: `event_erased` and `object_erased` lines, plus their principal twins when the directory knows the account | `retention.py:124-129` → `record_event_erased` (`deletion_manifest.py:554-587`) |

A note forget reaches: the note row and its history text (`notes.py:554-570`); every reply that
cited the note (030 `:46`, F23); every unsent `owner_answer` if any reply cited it (F24); every
unsent `owner_reply` (039 `:71`); manifest lines `note_forgotten` and one `note_text_forgotten`
per source event (`deletion_manifest.py:629-647`). It does not reach the note's source message
(MEM-1 security M1; H5b).

### Design, fixed

1. **Rules have one place; the dry run reads it.** Three kinds of selection exist, and each gets
   one home that both the erasure and the dry run read:
   - **Rules held in Python** (rows 1 to 4, 23, the scope selectors and the code-held sweeps) are
     factored into named read functions or shared SQL fragments that the erasure keeps calling.
     Same statements, same rows: a refactor, not a behaviour change.
     - `db/retention.py`: `provider_object_group(conn, ctx, event_id, connection_id,
       provider_id)` (the select of `_erase_group`); `unshared_bodies(conn, ctx, hashes, *,
       excluding)` (the body rule, written once: "no retained event of the owner outside
       `excluding` shares the hash"; the erasure calls it after marking with `excluding=()`);
       `obligations_reached(conn, ctx, event_id, row)` (the obligation select of
       `_staged_research_of`, which keeps its name and now calls it); `chat_event_ids(conn, ctx,
       connection_id, resource_id)` (the select of `erase_chat`); and one function for the
       owner-wide sweep of row 4.
     - `memory/conversation.py`: `owner_chat_event_ids(conn, ctx)` (the select of `forget_all`).
     - `memory/owner_profile.py`: the `WHERE` fragments of the two `forget_chat` sweeps become
       module constants used by the `UPDATE`s and by the dry run's counts.
     - `memory/notes.py`: one helper, `note_event_refs(conn, owner_id, note_id)`, for the
       derivation read that `forget` already runs twice (`:526-533`, `:541-548`).
   - **The owner-task rule** is `chat_erasable_obligations` (DR1a-2). The dry run reaches it only
     through `obligations_reached`, which DR1a-2 part B proved equal to the triggers' selection on
     every 037 shape (`tests/integration/test_staged_research_origin.py`). No new SQL spells it.
   - **Rules held only in trigger SQL** that are more than an identity key: row 17's "no other
     eligible source" and row 20's unsent-notice set. These move into two views (part A,
     [decision] D1) that the recreated triggers and the dry run both read.
   - **Everything else is an identity key** the trigger already names (`event_id`, `seq`,
     `fact_supports`, `alias_sources`, `owner_note_derivations`, `skill_version_support`, the
     `(connection, provider_id, revision)` of a staged copy, a `cited_json` reference). The dry run
     follows the same keys. A key is not a rule (lessons: erase by identity).
2. **The reach is a closure, computed in `pa.db.erasure_reach` (new).**
   `reach_of_events(conn, ctx, targets) -> ErasureReach` takes the event IDs the erasure will mark
   (scope selector, then each group, then the staged research of the original events only, as
   `erase_event_body` does; no recursion) and follows rows 5 to 22 to a fixed point: facts and
   notes and obligations reached, then the replies, memory entries and actions that cite them,
   then F24's answer condition over every reached reference. It keeps the **identities** of every
   reached row per store (never text), and counts only rows whose state will change (a task
   already titled `Source erased`, an already redacted action or an already erased fact is not
   counted again). `kept` holds what the scope touches but the rules keep, with the reason: owner
   tasks of the same chats (DR1a-2), texts shared with a retained message, pages that still rest on
   another eligible source, notices being dispatched (`dispatching` keeps its state).
   `read_back(conn, ctx, reach) -> ReadBack` re-reads every kept identity and reports, per store,
   how many are still in their earlier state.
3. **One read transaction, read-only, owner-scoped.** `Database.reader()` yields an autocommit
   read-only connection (`src/pa/db/connection.py:102`, `:119`, `:185-190`), so separate selects
   could see different snapshots. The dry run runs `BEGIN` on that connection, every select, then
   `COMMIT`: one WAL snapshot. It never takes `store.writer`. Every select binds `ctx.owner_id`.
   After the commit, outside any transaction: manifest membership (`has_event`, `_has`; they read a
   file) and the rendering. The erasure runs between the dry run's and the read-back's transactions,
   never inside one.
4. **Scopes, in `pa.ops.forget_preview` (new).** One function per owner act, each returning an
   `ErasurePreview`, plus a runner that previews again at confirm time, runs the **unchanged**
   erasure, and reads back:
   - `preview_forget_chat(store, ctx)` and `forget_chat_checked(store, ctx, profile)`;
   - `preview_erase_chat(store, ctx, chat_ref)` and its runner, for `exclude --forget`;
   - `preview_forget_note(store, ctx, note_id)` and its runner;
   - `preview_forget_connection(store, ctx, connection_id)`, a reader only ([decision] D6).

   `OwnerProfile` gains two thin methods, `preview_forget_chat(ctx)` and
   `forget_chat_checked(ctx)`, that delegate here, so `ConversationCommands` keeps its constructor
   and the transports that build it (`channel/inbound.py:310-314`, `cli/program.py:669`) do not
   change.
5. **Typed records, counts only.** `ErasurePreview` (frozen) holds the scope kind, a count per
   `ErasureStore` (a closed `StrEnum`, one member per store of the table plus `replies_deleted`
   and `digest_lines_shared`), `kept` counts per `KeptReason`, `not_reached: tuple[NotReached,
   ...]`, the manifest state (`now`, `at_next_start`, `unavailable`) and when it was computed. No
   field is a string read from the database. `ForgetOutcome` holds the preview at confirm time, the
   `ReadBack` and `failure: ErrorCategory | None`.
6. **What cannot be reached is named, never counted as erased** (`NotReached`, closed):
   - `backups`: "backups made before now keep it until they rotate out (the newest 7 are kept, one
     a day by default); a restore erases it again from the deletion record" (audit #27; numbers from
     `BACKUP_KEEP` and the setting defaults, [decision] D4);
   - `telegram_copy` (`/forget chat`): the messages in Telegram itself;
   - `exports`: a memory export file is outside erasure (`memory_view.py:318-320` already says so);
   - `source_message` (note forget): the message the note came from stays (H5b offers it);
   - plus the `kept` reasons of design 2.
7. **Rendering, three interfaces.**
   - **Text** (`render_preview`, `render_outcome`): one fixed head, one line per store group with a
     count above zero, the `kept` line, the not-reached line, the confirm line. Code-written,
     English, language-neutral data (AD-30). Example for `/forget chat`:

     ```text
     This erases everything I stored from our chat. It reaches:
     · your messages to me: 42; my replies: 40; search entries: 42
     · notes from your messages: 3; profile lines: 1; facts: 2; profile pages: 1
     · tasks that lose their text: 1 (2 tasks you made stay as they are)
     · unsent messages cancelled: 2 answers, 1 command reply
     · deletion record: 42 messages listed now
     Not reached: backups made before now keep it until they rotate out (the newest 7, one a day by default); the chat in Telegram itself.
     Send /forget chat confirm to do it.
     ```

     After the erasure: `Erased: ...` with the counts, then `Checked afterwards: nothing of it is
     left.` or, per store, `N still stored (<reason>)`. A failure starts `Not finished
     (<category>): 12 of 42 messages were erased; 30 are still stored with what was built from
     them. Send /forget chat confirm again to finish.` and the reply is a refusal with that
     category.
   - **Telegram.** The text renders under `PREVIEW_LIMIT = 1400` itself, so `clip_reply` never cuts
     it. The worst case of a closed store set is measured and fits; the cut exists only as a guard:
     it drops whole store lines from the bottom of the store list and says `+N more lines not
     shown`, and it never drops the head, the not-reached line or the confirm line. Counts carry
     no personal text, so the preview is shown whatever the minimal-replies setting says (the S6
     rule for cards, [decision] D8).
   - **Terminal.** The same text through `LocalOwnerChannel`. `cli/session.py:_forget` keeps its
     `y/N` prompt and sends `/forget chat confirm` on yes (`:546-574`). `cli/voice.py:611-614`
     splits the chat text at the confirm line; part C makes that split structural (the last line)
     instead of `" Send /forget chat confirm"`.
   - **App (R6, later).** `preview_parts(preview)` returns the S6 card parts, all `{"t": "fixed",
     "origin": null, "altered": false}`, and `preview_to_json(preview)` the view model. In an API
     session `/forget chat confirm` is held as a `command` confirmation item (APP-api-v1 at
     `b1156a2`, "Named exception to R4, 2"); its card shows these parts. The route and the card are
     H1b's; the contract amendment is the orchestrator's (see "Orchestrator contract").
8. **The confirm steps stay.** `/forget chat` and `/forget chat confirm` keep their grammar
   (`src/pa/channel/owner_router.py:117-120`). The confirm is not bound to the ask-time preview
   ([decision] D7): it previews again just before it runs, so a message stored in between is
   erased and counted, and the after-report states what happened.
9. **Sources of memory items (goal 1), in `pa.memory.source_labels` (new).**
   `label_sources(conn, ctx, refs) -> tuple[SourceLabel, ...]` reads only `source_events`,
   `connections`, `source_retractions` and whether a body row exists; never a body, a handle or a
   chat name ([decision] D2). A `SourceLabel` is typed: `who` (`owner_chat`, `owner_command`,
   `own_message`, `contact_message`, `gone`), `interface` (from H0's `interface_of` for owner chat
   turns), the provider's display name (`source_name`, `src/pa/cli/voice.py:82`), the Brussels date
   of the source's own time (`anchor.at`, else `observed_at`), and `text_kept` (false when retention
   dropped the body, AD-31 section 3: "message text no longer kept"). Classification is by
   structure only: the `owner_command:chat:` prefix, the `owner_command:` prefix, `from_me`, the
   connection's provider. An erased, retracted, unknown or other-owner event is `gone`.
   - **Listing** (`john memory`, `/memory`): each note and profile line shows its labels after the
     ID (`#3fa2c1d0 · from your message in Telegram, 2026-10-26 · evictable · <text>`), at most two
     and `and N more`. A note with no source says `you stated it`. Digest lines stay counts by kind,
     each with `from N chats, M messages, newest <date>`, and no digest text (AD-31 item 4).
     Owner-fact digest lines are the `facts` the app shows; they get the same summary.
   - **Export** (terminal only): each line gets its labels, escaped like the text.
   - **App later:** `MemoryEntry.sources` (a defaulted field, so `appserver/views.py:452-489`
     keeps working unchanged); the JSON field is a contract amendment.
   - The voice says the listing in chunks and keeps exact pieces; a chunk it cannot say is sent as
     code wrote it (`say_listing`, `memory_view.py:340-353`), so a label is never lost.
10. **Rules respected.** No regex, keyword or phrase list over the owner's or the model's words: the
    dry run and the labels read columns and prefixes code wrote. Typed failures: a store error in
    the dry run is `source_unavailable` and the owner gets that refusal, never a preview of zeros;
    an erasure that raises is reported with its category and the read-back; unexpected leftovers in
    a read-back are `verifier_failed`. No network, model or file I/O inside a transaction. No third-
    party text and no owner text in a preview or after-report.

### Decisions

- **[decision] D1. Where the trigger-held rules live.** Recommendation: **(a)** part A, migration
  041, adds two views and recreates the triggers that hold those rules to read them, every other
  statement unchanged (the DR1a-2 pattern):
  - `unsent_owner_notices(owner_id, action_id, template)`: `notify_owner` actions with `redacted =
    0` in `proposed`, `awaiting_approval`, `ready` or `known_not_sent`, with the payload template.
    Recreated to read it: 025's four reply triggers (only their `UPDATE actions` statement; F24's
    `EXISTS` stays as it is), 030 `erase_cited_replies_on_note_removal`, 032
    `erase_unsent_briefing_notices`, 039's five triggers. 11 triggers.
  - `memory_page_eligible_sources(owner_id, page_id, event_id)`: a page's sources that are in
    `retrieval_eligible`. Recreated: 007 `erase_memory_pages` and `forget_connection_pages`. 2
    triggers. The dry run asks "has an eligible source outside `T`"; the trigger, after marking,
    asks "has an eligible source".

  Alternative **(b)**: no migration; the dry run states these two predicates once in
  `erasure_reach.py`, and a test pins the bodies of the 13 triggers by hash so a later change fails
  until the dry run is re-checked. It is smaller, but it is a second copy of two rules, which this
  brief's goal excludes. AD-38 listed H5a with no contract; (a) changes that, and this brief records
  it.
- **[decision] D2. What a source label shows.** Recommendation: who, interface, provider and
  Brussels date, never a contact handle or a chat name. A chat name needs the WhatsApp folder, which
  only `app.py` knows (the MEM-1 D5 limitation). Alternative: chat names, wired through `app.py`
  (an H0/H1 path).
- **[decision] D3. Note forget becomes two steps.** Recommendation: `/memory forget <id>` changes
  nothing and shows the preview (the replies it blanks, F23; the command replies it cancels, 039;
  the source message it does not reach); `/memory forget <id> confirm` forgets and reports. It adds
  `MemoryAction.FORGET_CONFIRM` and one grammar line (`owner_router.py:168-173`), so it is part C,
  and it moves `/memory forget` out of APP-api-v1's "run at once" list into "held" (contract
  amendment). The chat `memory` tool's forget is unchanged (H5b, TV2-a's file). Alternative: one
  step, with the after-report only.
- **[decision] D4. Backups: named, not counted.** Recommendation: name them with the rotation rule.
  Counting needs the backup folder, which only `Settings` knows; neither `ConversationCommands`
  nor `MemoryView` has it. Alternative: a `backups` seam from the runtime and the terminal (H0/H1
  wiring).
- **[decision] D5. `john sources exclude <chat> --forget` asks first.** Recommendation: print the
  preview, ask `Erase it? [y/N]` through the existing `_confirmed` (`src/pa/web/cli.py:148-169`),
  add `--yes` to `exclude` as the site verbs have it, and print the after-report. Without a terminal
  and without `--yes` it refuses (`NO_TERMINAL`), like the site verbs. This changes a scripted
  `--forget` run: it now needs `--yes`.
- **[decision] D6. Connection forget: a reader, no command.** Recommendation: build and test
  `preview_forget_connection`, add no owner command (none exists; audit #28 "no owner command
  forgets a Gmail or Calendar connection" is owner decision C).
- **[decision] D7. The confirm is not bound to the ask-time preview.** Recommendation: no binding;
  the confirm previews again and the after-report states actual counts. Alternative: a preview
  digest in the confirm line, `stale_revision` when it differs; it would break the exact
  `/forget chat confirm` line that Telegram, the terminal and the API already share.
- **[decision] D8. Preview whatever minimal replies says.** Recommendation: yes, it holds counts
  only; the owner must never confirm unseen (APP-api-v1 S6).
- **[decision] D9. F24 in the preview.** Recommendation: count the answers the triggers cancel, as
  they do, without splitting "answers that used these messages" from "cancelled by the broad rule".
  The split is useful for the F24 fix and stays with it.
- **Decided. Part split.** Part B shares no file with TV2-a and can start once part A is merged and
  the tip contains H0 (`b1156a2`). Part C touches `channel/commands.py`, `owner_router.py`,
  `cli/session.py`, `cli/program.py` and `test_command_parity.py`, which TV2-a is editing, so it
  starts after TV2-a merges.

## Part A — integration-owner contract commit (if D1 (a))

One commit, `H5a: erasure rules read from two views`, that keeps the whole suite green on its own.

1. **Migration `041_erasure_rule_views.sql`.**
   1. `CREATE VIEW unsent_owner_notices AS SELECT owner_id, action_id,
      json_extract(payload_json, '$.arguments.template') AS template FROM actions WHERE redacted =
      0 AND capability = 'notify_owner' AND state IN ('proposed', 'awaiting_approval', 'ready',
      'known_not_sent')`.
   2. `CREATE VIEW memory_page_eligible_sources AS SELECT p.owner_id, p.page_id, e.event_id FROM
      memory_page_sources p JOIN source_events e ON e.owner_id = p.owner_id AND e.event_id =
      p.source_event_id JOIN retrieval_eligible r ON r.owner_id = e.owner_id AND r.event_seq =
      e.seq` (no body column is selected).
   3. Drop and recreate the 13 triggers of D1 (a). In each, the `UPDATE actions` `WHERE` becomes
      `owner_id = <owner> AND action_id IN (SELECT action_id FROM unsent_owner_notices WHERE
      owner_id = <owner> AND template <op> <its templates>)` plus, for 025 and 030, the unchanged
      `EXISTS` over `cited_json`; the `SET` clauses (025's `CASE`) and every other statement stay
      byte for byte. 007's two `NOT EXISTS` become `NOT EXISTS (SELECT 1 FROM
      memory_page_eligible_sources s WHERE s.owner_id = memory_pages.owner_id AND s.page_id =
      memory_pages.page_id)`.
   4. No owner-task spelling (DR1a-2's policy test scans 041 and later).
2. **Tests in the same commit** (`tests/integration/test_migration_041.py`):
   1. **Effect equivalence (differential).** Twin databases seeded at 040 from one fixture; one
      stays at 040, one is migrated to 041. On both, the same erasures run as **raw SQL only**
      (lessons, 27 Nov): `UPDATE source_events SET retention = 'erased'`, an `INSERT INTO
      source_retractions`, an `INSERT INTO obligation_redactions`, `UPDATE fact_changes SET erased
      = 1`, `DELETE FROM owner_notes`, `UPDATE connections SET state = 'forgotten'`. The rows of
      `actions` (state, `redacted`, payload, preview), `conversation_turns` and `memory_pages`
      (state, `page_json`) are identical. The fixture holds every template (`owner_answer`,
      `owner_reply`, `briefing`, `briefing_item`, another template), every state including
      `dispatching` and `confirmed`, a redacted row, another capability, another owner, and pages
      with zero, one and two eligible sources. *Catches: a recreated trigger that selects other
      rows.*
   2. **Recreated bodies.** Each differs from its earlier body only in the replaced clause (the
      comparison of `test_migration_037.py:321`). *Catches: a dropped statement.*
   3. **Downgrade.** `tests/integration/test_schema_downgrade.py` passes with
      `schema_support.downgrade_newest` as it is. *Catches: an update path the DR1c tests cannot
      fake.*
   4. Schema snapshot tests updated for two views and 13 recreated triggers.
3. **Records.** `docs/delivery/status.md`: one dated line (commit, migration 041, gate counts).

## Part B — slice `slice/h5a-explain-and-forget`

**Start condition.** Part A merged (or D1 (b) recorded); the slice is cut from a tip that
contains `b1156a2` (H0's `interface_of`).

**Allowed paths:**

- `src/pa/db/retention.py`: the factored selections of design 1; `erase_event_body`,
  `erase_chat`, `_erase_group` and `_staged_research_of` call them. No change to what they select.
- `src/pa/db/erasure_reach.py` (new): `ErasureStore`, `KeptReason`, `ErasureReach`, `ReadBack`,
  `reach_of_events`, `reach_of_note`, `reach_of_connection`, `read_back`, and `REACH_OF_TRIGGER`
  (trigger name → `ErasureStore`, for the registry test).
- `src/pa/memory/conversation.py`: `owner_chat_event_ids`, used by `forget_all` (the hunk at
  `:917-946`; `:932-961` on `b1156a2`).
- `src/pa/memory/owner_profile.py`: the two sweep fragments as constants; `preview_forget_chat` and
  `forget_chat_checked` (thin, delegating to `pa.ops.forget_preview`). `forget_chat` selects the
  same rows.
- `src/pa/memory/notes.py`: `note_event_refs` only.
- `src/pa/memory/source_labels.py` (new): `SourceLabel`, `label_sources`.
- `src/pa/ops/forget_preview.py` (new): `NotReached`, `ManifestState`, `ErasurePreview`,
  `ForgetOutcome`, the scope functions and runners of design 4, `render_preview`,
  `render_outcome`, `preview_parts`, `preview_to_json`, `PREVIEW_LIMIT`.
- `src/pa/ops/memory_view.py`: sources in `MemoryEntry` (defaulted field), the listing, `counts`
  unchanged, the digest summary, the export; `_label` uses the labels.
- `src/pa/web/cli.py`: `exclude --forget` preview, `--yes`, after-report (D5).
- `docs/delivery/traceability.toml`: the `H5a` entry only.
- Tests: new `tests/integration/test_forget_preview.py`, `tests/integration/test_forget_preview_world.py`
  (the rich world and the differential oracle), `tests/integration/test_memory_sources.py`,
  `tests/unit/test_forget_preview_render.py`, `tests/policy/test_erasure_reach_registry.py`;
  appended to `tests/unit/test_memory_view.py`, `tests/integration/test_sources_command.py`, and
  helpers in `tests/integration/memory_view_support.py` and `conversation_support.py`.

**Frozen contracts consumed:** `pa.core` unchanged (`ErrorCategory`, `TrustedContext`,
`RetentionState`, `OwnerInterface`); migrations up to 041 (040's `chat_erasable_obligations`, 041's
two views); `erase_event_body`'s order (commit, checkpoint, then manifest lines); `OwnerNotes.forget`'s
write-ahead order; `DeletionManifest` (`has_event`, `is_note_forgotten`; read only); `interface_of`
and `APP_CHAT_ID` (H0); `clip_reply` and `MAX_REPLY_CHARS`; `source_name`; `dropped_text_notes`.

**Forbidden in this slice:** a migration, core type or `uv.lock` change (stop and report); any change
to what an erasure selects or writes, its transaction boundaries or its order; fixing F23, F24 or
#30; `channel/commands.py`, `channel/owner_router.py`, `channel/inbound.py`, `cli/session.py`,
`cli/program.py`, `cli/voice.py`, `agents/chat_tools.py` and every other TV2-a path;
`ops/runtime.py`, `src/pa/app.py` and `src/pa/appserver/` (H0/H1); a regex, keyword or phrase list
over owner or model words; reading a body, a handle or note, digest or reply text in the dry run or
the labels; live calls and GPU runs.

## Part C — slice `slice/h5a-forget-commands`

**Start condition.** TV2-a merged into `integration/teacher-improvements`, part B merged.

**Allowed paths:** `src/pa/channel/commands.py` (`ConversationCommands.handle`, its two `case`
arms only); `src/pa/channel/conversation_text.py`; `src/pa/channel/owner_router.py`
(`MemoryAction.FORGET_CONFIRM` and its grammar line, D3); `src/pa/ops/memory_view.py` (the
two-step forget); `src/pa/cli/session.py` (the `y/N` of `john memory forget`); `src/pa/cli/program.py`
(`_memory_line` for the confirm form); `src/pa/cli/voice.py` (the forget branch at `:611-614` and the
help detail at `:371-378`); tests: `tests/integration/test_command_parity.py`,
`tests/unit/test_owner_router.py`, `tests/unit/test_cli_voice.py`,
`tests/integration/test_telegram_memory_command.py`, `tests/unit/test_memory_view.py`.

**Design:** `FORGET_ASK` answers `render_preview(profile.preview_forget_chat(ctx))`;
`FORGET_CONFIRM` answers `render_outcome(profile.forget_chat_checked(ctx))`, raising its typed
failure as a refusal with that category (so the terminal and the API see the category). An empty
reach answers `NO_CHAT_FORGET_TEXT`, and a confirm on an empty reach says nothing changed. The
memory view's `forget` answers the note preview; `forget_confirm` runs and reports.
`channel/inbound.py` and `cli/local_channel.py` pass the action value through unchanged.

**Forbidden:** the same as part B, minus the paths above.

### Overlap checks

| Slice | Its paths | Shared with H5a | Resolution |
|---|---|---|---|
| TV2-a (in progress) | `obligations/service.py`, `channel/commands.py`, `owner_router.py`, `edit_confirm.py`, `tap_handler.py`, `notifications.py`, `inbound.py` (fixed lines), `agents/chat_tools.py`, `cli/session.py`, `cli/program.py`, `cli/views.py`, `test_command_parity.py` | part C only: `commands.py`, `owner_router.py`, `cli/session.py`, `cli/program.py`, `test_command_parity.py` | part C starts after TV2-a merges; part B touches none of them |
| H0 (merged at `b1156a2`) | `pa.core` (`OwnerInterface`), `memory/conversation.py` constants and `interface_of` (`:106-123`), APP-api-v1 | `memory/conversation.py`, another hunk | part B consumes `interface_of`; cut from a tip with `b1156a2` |
| H1a (later) | `ops/runtime.py` (ask), `memory/conversation.py` (question selection), `agents/chat_context.py`, `appserver/api.py` | `memory/conversation.py` (H5a: `forget_all` only) | the second to merge resolves one hunk |
| H1b (later) | `channel/edit_confirm.py`, `tap_handler.py`, `web/`, `appserver/` | none; H1b consumes `preview_parts` for the held `/forget chat confirm` card | contract amendment below |
| H2a (later) | `cli/lazy_ask.py`, `cli/ask.py`, `appserver/auth.py` | none | — |
| H5b (later) | `memory/notes.py`, `agents/chat_tools.py` | `memory/notes.py` (H5a: `note_event_refs` only) | H5a merges first; H5b uses `preview_forget_note` and the event-erasure preview for "also forget the source message" |
| MEM-1 (merged) | read lanes, `memory/digest.py` reader | none | the digest summary uses `digest_items`, unchanged |

## Orchestrator contract

- **Part A** (D1 (a)): migration 041, the two views and 13 recreated triggers, with its tests. If
  another contract takes 041 first, renumber. If D1 (b) is chosen, there is no part A and part B
  carries the trigger-body pin test instead.
- **Later, with H1b or an APP slice (not part of H5a):** amend `docs/slices/APP-api-v1.md`:
  `sources` on `GET /api/v1/memory` notes (from `MemoryEntry.sources`), the forget preview view
  model (`preview_to_json`) and the card `preview` parts of the held `/forget chat confirm` item
  (`preview_parts`); with D3, move `/memory forget` from "not held" to a held `command` item.
- **Records:** the `H5a` traceability entry (each part updates it); a status line per part. AD-38
  section 3 row H5a says "Contract: none"; the orchestrator notes D1 there when part A merges.

## Acceptance behaviour

Each item maps to a test and names the defect it catches. Fixtures are synthetic. The **rich
world** is one helper used by items 1 to 8: two owners, each with owner chat turns stored from
Telegram, the terminal (`CLI_CHAT_ID`) and the app (`APP_CHAT_ID`); replies citing events, notes,
facts and obligations; notes, profile lines and digest lines (one resting on chats A and B, one on
B only); facts and aliases with supports; profile pages and a page with two sources; an extracted
task in the control chat, two owner tasks and a WhatsApp task with custom steps and cached run
output; staged research; actions of every template and state, including `dispatching`; personal
chunks with vectors, observation chunks and step snapshots; quarantine rows, staged sync copies and
a calendar slot; two messages in different chats with the same text; owner B with the same content
hashes, chat IDs and note text.

*Dry run equals erasure (part B)*

1. **Store by store.** For each scope (`/forget chat`, `erase_chat` for chat A, a note forget, a
   connection forget), the preview's count per `ErasureStore` equals the rows that changed in that
   store when the real erasure then runs, measured by an independent oracle in the test (owner-
   scoped snapshots of every table before and after, compared row by row; never the dry run's own
   SQL). *Catches: a preview that drifted from the erasure; the "selects too widely" class (F1,
   F23, F24) hidden from the owner.*
2. **Owner tasks kept.** `/forget chat` counts the extracted task as redacted and the two owner
   tasks under `kept` (`owner_task`), and afterwards they keep their titles. Erasing the owner-task
   event itself counts that task as redacted. *Catches: a second, diverging owner-task rule.*
3. **Another owner.** Owner B's rows are never counted and are byte-identical after owner A's
   erasure, with identical content hashes, chat IDs, note text and reply references. *Catches: a
   selection without the owner bound.*
4. **Shared digest line.** The A+B line is counted once under `digest_lines` and once under
   `digest_lines_shared`, and is removed by the chat A erasure (AD-31 clarification 5). The B-only
   line is neither counted nor removed. *Catches: double counting; a per-chat precision the
   trigger does not have.*
5. **Shared text.** The message in chat A whose text a retained message in chat B shares is counted
   under `kept` (`shared_text`), its body row survives, and the after-report says so. *Catches: an
   overclaim of text removal (lessons: erase by identity).*
6. **Half-way failure.** `erase_event_body` patched to raise `PaError(SOURCE_UNAVAILABLE)` on the
   3rd of 5 owner chat messages, and separately `sqlite3.OperationalError`: the outcome's failure
   is `source_unavailable`; it says 2 erased and 3 still stored; its read-back counts equal the
   database; a second run finishes and reads back zero. *Catches: a "Done" after partial work; an
   empty success.*
7. **Read-back.** After each scope's erasure, every store reads back zero except the `kept`
   reasons, which are reported with their reason. Negative control: an identity the erasure never
   touches, put into the reach by the test, reads back as left and the outcome is
   `verifier_failed`. *Catches: a read-back that always says zero.*
8. **Backups named.** With `create_backup` taken before the erasure, the backup file (opened read-
   only) still holds the erased message's body; the preview and the after-report name `backups` as
   not reached and never count them as erased. *Catches: "erased" claimed for copies that keep the
   text (audit #27).*
9. **One snapshot.** A hook commits a new owner chat message between two of the dry run's selects:
   the preview is the state before that commit in every store. *Catches: counts read from two
   states.*
10. **Read-only.** The dry run and the read-back run with `store.writer` replaced by a stub that
    raises; both succeed. *Catches: a "dry run" that writes or takes the one writer.*
11. **Counts only.** The rich world's bodies, notes, digest lines, replies, task titles, handles
    and chat IDs carry sentinel strings; no sentinel appears in `render_preview`, `render_outcome`,
    `preview_parts`, `preview_to_json` or the labels; `ErasurePreview` and `ForgetOutcome` hold no
    `str` read from the database (checked over their fields). *Catches: third-party or erased text
    in a preview.*
12. **Typed failures.** A dry run on a store whose reader raises `sqlite3.OperationalError` gives
    `source_unavailable` and no preview text; an unknown note keeps today's not-found reply; a
    note forget in personal mode with no manifest keeps today's `_NO_MANIFEST` refusal and shows no
    preview. *Catches: a failed count shown as zeros.*
13. **Manifest state.** With a manifest attached the preview says `listed now` and counts the
    identities not yet listed (an already listed object is not counted again); with none attached
    (the terminal's store) it says `at the next start`; after the erasure and a reopen,
    `reconcile_manifest` lists them. *Catches: a promise of a record that is not written.*
14. **Telegram limit.** The worst-case preview (every store at 9,999,999, every not-reached item)
    is at most `PREVIEW_LIMIT`, and `PREVIEW_LIMIT <= MAX_REPLY_CHARS`; `clip_reply` returns it
    unchanged. With a tiny injected limit the head, the not-reached line and the confirm line stay,
    whole store lines go from the bottom, and `+N more lines not shown` states N. *Catches:
    `clip_reply` cutting the confirm line; a silent cut.*
15. **Minimal replies.** With minimal replies on, the preview is the same text. *Catches: a
    confirm made unseen.*
16. **No behaviour change.** The factored functions return what the inline SQL returned on the rich
    world (the earlier SQL kept in the test as the oracle), and these suites pass unchanged:
    `test_migration_037.py`, `test_migration_040.py`, `test_staged_research_origin.py`,
    `test_memory_recall_erasure.py`, `test_erasure_followups.py`, `test_erasure_staged_identity.py`,
    `test_intake_erasure.py`, `test_workflow_erasure.py`, `test_profile_citation_erasure.py`,
    `test_deletion_manifest.py`, `test_body_retention.py`, `test_excluded_chat_retention.py`,
    `test_conversation_log.py`, `tests/policy/test_owner_task_rule_boundaries.py`. *Catches: a
    refactor that changes what an erasure reaches.*
17. **Trigger registry (policy).** Every trigger in a freshly migrated schema (`sqlite_master`)
    that fires on an update of `source_events` (17 on `retention`, plus `retrieval_event_update`),
    on `connections.state` or `connections.generation`, on a `source_retractions` insert, an
    `obligation_redactions` insert, `fact_changes.erased` or an `owner_notes` delete is a key of
    `REACH_OF_TRIGGER` (or of its short, named list of triggers that change no stored data, such as
    the context-epoch triggers), and every key exists. *Catches: a later migration adding an
    erasure the preview does not count.*
18. **Sources.** A note from an owner Telegram message sent 2026-10-25T23:30Z reads `from your
    message in Telegram, 2026-10-26`; one sent 2026-10-25T00:30Z reads `2026-10-25`; terminal and
    app turns read `in the terminal` and `in the app` (H0 `interface_of`); a digest line from a
    contact's WhatsApp message reads `a contact's WhatsApp message`; a `from_me` WhatsApp message
    reads `your WhatsApp message`; a source whose body retention dropped adds `text no longer kept`;
    a pinned note with no source reads `you stated it`; three sources show two and `and 1 more`.
    *Catches: UTC dates, a fixed offset, owner/contact confusion, the note's own date shown as the
    source's.*
19. **Labels never read text.** With `EventRepository.get_body` and every body read patched to
    raise, labels still render; an erased, a retracted, an unknown and another owner's event all
    read `a source that is gone`. *Catches: a label that resurrects or leaks a source.*
20. **Digest summary.** The listing shows each digest kind with `from N chats, M messages, newest
    <date>` and no digest text, `with_whom` or `when`; the export lines carry labels, escaped.
    *Catches: digest text in the listing (AD-31 item 4).*
21. **`exclude --forget` (D5).** The preview prints before anything changes; `n` erases nothing;
    `y` erases and prints the after-report; `--yes` skips the question; no terminal and no `--yes`
    gives `NO_TERMINAL` and erases nothing. *Catches: an erasure before the owner saw it.*
22. **DST in reports.** The after-report and the labels on 25 Oct 2026 use Europe/Brussels dates.

*Commands (part C)*

23. **`/forget chat` in three interfaces.** The same preview text and the same after-report from
    Telegram (`InboundLoop`) and the terminal (`LocalOwnerChannel`), added to
    `test_command_parity.py`; a failed confirm is a refusal with the category in both. *Catches:
    two products (AD-38 R4).*
24. **Terminal flow.** `john forget chat` shows the preview lines, asks `y/N`, and on yes shows the
    after-report; `cli/voice.py` keeps every preview line and drops only the confirm line.
    *Catches: a voice rewrite that hides the counts.*
25. **Note forget, two steps (D3).** `/memory forget <id>` changes nothing (rows identical) and
    previews the note, the replies it blanks, the unsent answers and command replies it cancels, and
    the source message it does not reach; `/memory forget <id> confirm` forgets and reads back; a
    forwarded or quoted confirm is refused like every command. *Catches: a forget that runs on the
    first line; F23 hidden.*

**Check commands:**

```powershell
uv run ruff check . ; uv run ruff format --check . ; uv run pyright ; uv run pyright --pythonplatform Windows
uv run pytest tests/unit tests/policy tests/contract -q
uv run pytest tests/integration -q -k "forget or erasure or retention or deletion or memory_view or memory_sources or sources_command or conversation_log or migration_037 or migration_040 or migration_041 or staged_research or profile_citation or body_retention or schema_downgrade"
uv run pytest tests/integration -q   # once, before reporting: shared erasure paths (D4.13 lesson)
```

Gate on exit codes, never on piped output (lessons).

**Evidence required:** test names per item; the real command tails with exit codes; for item 1 the
scope × store table with the preview count and the oracle count side by side; the measured worst-
case preview length (item 14); the list of files changed.

**Out of scope / follow-ups:**

- F24 (correlate the answer cancel with the answer's own turn) and F23 (eviction blanks replies):
  the preview makes both visible; fixing them changes erasure.
- Audit #30: erasing a big chat in one transaction or in batches, with one checkpoint.
- Audit #27: scrubbing or encrypting backups; #28 (Gmail search text after retention); #29's
  remainder (MCP servers are not in the manifest).
- A facts listing in the memory view (only digest owner-fact lines are shown, as counts).
- Chat names in labels (D2 alternative).
- The chat `memory` tool's forget preview (H5b, with TV2-a's `chat_tools.py`).
- The app's routes and screens for sources and the preview (H1b, APP slices, contract amendment).

## Implementer report

- Slice / branch / base → head commit:
- Files changed:
- Contracts consumed / changes requested:
- Commands run (real output tails):
- Acceptance evidence (item → test):
- Failure cases covered / not covered:
- Limitations, assumptions, open questions:

## Review

- Verdict: approve · changes required · blocked
- Findings (severity, file:line, failure scenario, fix):
- Verified vs assumed:

## Integration (orchestrator)

- Merged as commit:
- Checks on the integrated commit:
- Ledger updated (`docs/delivery/status.md`):

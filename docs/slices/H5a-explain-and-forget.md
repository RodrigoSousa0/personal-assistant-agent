# Slice H5a — explain and forget: where memory came from, what a forget reaches

## Brief

| Field | Value |
|---|---|
| Package / tasks | [AD-38](../decisions/AD-38-one-harness-three-interfaces.md) section 3 row H5a, and section 2 row "Forgetting" ("with H5, a per-store preview before it runs and a read-back after"). Rules: [AD-31](../decisions/AD-31-whatsapp-process-then-forget.md) section 4 and clarification items 4 and 5 (section 5 corrected 25 Nov), [AD-30](../decisions/AD-30-john-ai-chat-agent.md) section 5.1 and the D11.12 memory view, AD-38 S12 (erasure purges held confirmations). Builds on MEM-1 (recall lanes and their erasure) and DR1a-2 (`chat_erasable_obligations`, migration 040). Deep review 18 Nov ([deep-review-2026-11-18.md](../delivery/archive/deep-review-2026-11-18.md)) section 4.4: F23, F24, F27, F28 and the open audits #27 to #30 ([audit-2026-11-09.md](../delivery/archive/audit-2026-11-09.md) "Privacy and erasure"); section 5 item 2 ("a forget preview would have shown all three") |
| Human owner / reviewer | Rodrigo (integration owner) for part A; three-layer review plus security review (erasure, owner scope, what a preview may show) for parts B1, B2, B3 and C (AD-38 section 3: H5a gets a security review) |
| Base commit | Brief written on `9c104af`, readiness review folded in on `d8948a3` (`integration/teacher-improvements`, with H0 and TV2-a merged). Line numbers below are from `d8948a3` |
| Branches | A: an integration-owner commit; B1: `slice/h5a-reach-and-preview`; B2: `slice/h5a-memory-sources`; B3: `slice/h5a-exclude-forget`; C: `slice/h5a-forget-commands` |
| Merge order | A, then B1; B2 in parallel with A and B1 (it needs neither); B3 after B1; C after B1 and B2 (TV2-a is merged). Migration number 041 is reserved for A |
| Mode | fixture only. Synthetic data in temporary databases; no live account, no model call, no GPU |

**Readiness review (27 Nov 2026).** Verdict "ready with changes". The integration owner adopted
D1 to D9 with their recommendations and decided the review's findings F1 to F11; both are folded in
below and marked **decided**. One new choice found while folding them in is **[decision] D10**
(cached work the context epoch invalidates). The slice split is the reviewer's.

**How to read [decision].** An open owner choice is marked **[decision]** with a recommendation.
The slices implement the recommendation unless the integration owner records another choice in
this brief before part A.

**What this adds, in one line:** before any forget runs, John says how many rows of each store it
will reach and what it cannot reach, counted with the same selections the erasure uses; after it
runs, John reads those rows back and says what is left and why; and every memory item names where
it came from.

**Why (verified on `9c104af`, re-checked on `d8948a3`):**

- **Forget is blind today.** `/forget chat` answers a fixed text (`FORGET_ASK_TEXT`,
  `src/pa/channel/conversation_text.py:11-14`) and, after `/forget chat confirm`, a fixed "Done"
  (`FORGOT_TEXT`, `:15`), from `ConversationCommands.handle` (`src/pa/channel/commands.py:378-401`).
  `/memory forget <id>` acts at once (`src/pa/ops/memory_view.py:167-171`).
  `john sources exclude <chat> --forget` excludes the chat, then erases at once
  (`src/pa/web/cli.py:79`, `:179-183`, `:208-233`). None of them says what was reached.
- **The erasure fans out by trigger, more widely than the owner can see.** One erased event fires
  17 triggers declared `AFTER UPDATE OF retention ON source_events` (counted in a freshly migrated
  schema), plus `retrieval_event_update` (005) and the context-epoch trigger, and those cascade
  through 2 `owner_notes` delete triggers, 2 `obligation_redactions` insert triggers and 3
  `fact_changes.erased` triggers (the store table below). The deep review's F1, F23 and F24 are
  this pattern: chat-wide or citation-wide selections reach records the owner did not mean to
  forget.
- **Two code paths clear owner-wide stores.** `_erase_group` deletes every `observation` chunk and
  every `workflow_step_snapshots` row of the owner on every erasure (`src/pa/db/retention.py:492-497`),
  and `forget_all` deletes every `conversation_turns` row of the owner, whatever its event
  (`src/pa/memory/conversation.py:960`).
- **Every erasure also invalidates cached work** through the context epoch: `source_events`,
  `obligations` and `fact_changes` updates bump `context_versions.epoch` (005
  `context_source_events_update` and `context_fact_changes_update`, 006 `context_obligations_update`),
  and three epoch triggers then
  clear `context_buffers` (006 `context_buffer_invalidate`), ready `preparations` and ready
  `memory_pages` (007 `context_d4_derivatives`, `:56-61`) and every `specialist_runs` output (008
  `context_specialist_derivatives`). D10.
- **Half-way failures are reported as failures of the whole.** `forget_all` erases one event per
  writer transaction, each with a checkpoint (`src/pa/memory/conversation.py:955-956`; audit #30,
  "one checkpoint per message"). A failure at message k leaves 1..k-1 erased, and the owner gets
  only the refusal sentence of the category (`src/pa/channel/inbound.py:553-562`).
- **The terminal's `/forget chat` writes no deletion-manifest line at once.** The terminal opens
  its store without the manifest (`src/pa/ops/memory_view.py:147-149`), and `erase_event_body`
  writes lines only when one is attached (`src/pa/db/retention.py:124-129`); `reconcile_manifest`
  rebuilds them at the next open (`src/pa/ops/deletion_manifest.py:1174`). A preview must say which
  case applies, and must not open the manifest itself (`_manifest_ready` attaches it to the store
  as a side effect, `src/pa/ops/memory_view.py:192-197`).
- **Backups keep erased text** (audit #27): `BACKUP_KEEP = 7` (`src/pa/ops/backup.py:82`), scheduled
  every 24 h by default (`src/pa/ops/config.py:186-187`). A restore reapplies the manifest, but the
  backup files on disk hold the text until they are pruned.
- **Memory items do not say where they came from.** `_label` (`src/pa/ops/memory_view.py:97-104`)
  writes "from your message <date>" for any note with a source, using the note's `created_at`, not
  the source's date, and assuming the source is the owner's. Digest lines appear only as counts by
  kind (`:234-248`). The app's `facts` field is those digest counts
  (`src/pa/appserver/views.py:466-470`).
- **The binding reply limit is 1,500 characters, not 4,096.** `_reply` clips every Telegram reply to
  `MAX_REPLY_CHARS = 1500` (`src/pa/channel/inbound.py:118`, `:635`) under the 2,000-character
  payload cap; Telegram's 4,096 units (`src/pa/channel/telegram.py:233`) is only the adapter's last
  guard. `clip_reply` keeps the first lines and cuts the tail with "+N more lines, send /tasks"
  (`:725-750`), so a long preview would lose its last line, the confirm line.

**Goal (one sentence):** every memory item the memory view shows names its sources without
showing any source text, and every owner forget by command (chat, chat of a source, connection,
note) is preceded by a counts-only, owner-scoped, read-only per-store dry run computed in one read
transaction from the same selections the erasure uses, and followed by a read-back that proves each
store reached its erased state or says what is left and why. The chat `memory` tool's note forget
and the held-edit confirm are not in this slice (H5b).

### What an erasure reaches today (the trace)

`T` is the set of events one owner act marks erased. `erase_event_body`
(`src/pa/db/retention.py:73-130`) marks, in one writer transaction, the provider object's group
(`_erase_group`, `:453-512`: every retained revision, select `:464-468`, update `:469-479`) and the
group of every research event staged for the obligations the event reaches (`_staged_research_of`,
`:427-450`, called at `:103`, erased at `:107-119`). The scopes:

| Owner act | Entry point | How `T` is chosen | Extra code-held sweeps |
|---|---|---|---|
| `/forget chat confirm` | `ConversationCommands.handle` → `OwnerProfile.forget_chat` (`src/pa/memory/owner_profile.py:462-492`) → `ConversationLog.forget_all` (`src/pa/memory/conversation.py:932-961`) | retained events whose `provider_id` starts with `owner_command:chat:` (`:941-954`), each through `erase_event_body` | every `conversation_turns` row of the owner (`:960`); profile pages `owner-profile[-n]` erased (`owner_profile.py:472-476`); `owner_answer` actions not `dispatching` cancelled and redacted (`:477-490`); checkpoint. The two `forget_chat` sweeps run even when `T` is empty |
| `john sources exclude <chat> --forget` | `src/pa/web/cli.py:179-183`, `:208-233` → `erase_chat` (`src/pa/db/retention.py:133-158`) | retained events of `(connection, resource)` (`:142-150`), per WhatsApp connection | the exclusion list and the bridge log scrub (`src/pa/ops/sources.py:453-479`); `ChatNames.forget` (`web/cli.py:231`). All three are files, not database rows |
| `/memory forget <id>` | `MemoryView._act` → `OwnerNotes.forget` (`src/pa/memory/notes.py:507-571`) | none: one note | manifest lines first (`:534-538`), then delete, `_scrub_history` (`:805-812`) and `_prune_history` (`:815-836`) |
| Forget a connection | `ConnectionRepository.set_connection_state(..., FORGOTTEN)` (`src/pa/db/repositories.py:186-302`) | every event of the connection, by trigger 010 `forget_connection_sources` (`010_erasure_derivatives.sql:45`); the six `forget_connection_*` triggers (004, 007, 010, 013, 016, 018) and, through the generation bump, 013 `sync_generation_moved` and 020 `cancel_actions_on_connection_change` | `web_sites` (which fires 028 `erase_web_site_replies`), `workflow`/`observation`/`reference` chunks, step snapshots (`repositories.py:261-279`); manifest connection lines (`:285-301`). No `_staged_research_of`, no per-event `erase_event_body`. No owner command reaches it today: only `reapply_deletions` calls it (`deletion_manifest.py:1277`) |

033 `erase_mcp_server_replies` fires only on `DELETE FROM mcp_servers`, which only `mcp forget`
runs (`src/pa/mcp_client/registry.py:709`); no H5a scope reaches it. Part A's twin test and the
registry test (item 21) cover it.

Per store, for an event set `T` (the latest trigger versions; migration files under
`src/pa/db/migrations/`):

| # | Store | What the erasure does | Where the selection lives |
|---|---|---|---|
| 1 | source events | marked `erased` | `_erase_group` (Python) |
| 2 | message texts (`source_bodies`) | deleted unless another retained event of the owner shares the hash | `retention.py:499-511`, one `DELETE ... NOT EXISTS` (Python) |
| 3 | quarantine rows | deleted | `retention.py:484-488` (Python) and 018 `erase_quarantine_rows` (`:73`) |
| 4 | observation chunks, step snapshots | every row of the owner, once `T` is not empty | `retention.py:492-497` (Python) |
| 5 | personal chunks, their FTS rows, vectors | deleted by event; FTS by trigger; vectors by cascade, one row per chunk and vector generation | 016 `erase_event_chunks` (`:84`), FTS delete (026 `:106`), `chunk_vectors` FK (026 `:119-120`) |
| 6 | evidence index (`retrieval_documents`) | row of the event's seq deleted | 005 `retrieval_event_update` (`:59`) |
| 7 | conversation turns, replies, turn index | owner turn deleted; reply by FK cascade; FTS by trigger; for `/forget chat`, every turn of the owner | 025 `erase_conversation_turns` (`:67`), `conversation_turns_fts_delete` (`:59`); `conversation.py:960` (Python) |
| 8 | facts | payload nulled, `erased = 1`, through `fact_supports` | 004 `erase_memory_payloads` (`:91`) |
| 9 | aliases | deleted through `alias_sources` | 004 (`:100-104`) |
| 10 | notes, profile lines, digest lines; their history | deleted when **any one** source is in `T`; history text scrubbed; `erase` row | 030 `erase_owner_notes_on_event_erasure` (`:83`); for a note forget, `_scrub_history` and `_prune_history` (Python) |
| 11 | chat skills | deleted through derivations | 029 `erase_chat_skills_on_event_erasure` (`:473`) |
| 12 | personal skill pointers | suspended through `skill_version_support` | 012 `erase_skill_derivatives` (`:168`) |
| 13 | obligations | title, due label and next action redacted: chat-wide `source` rows plus any row that cites the event; a redaction row | 040 `erase_obligation_and_run_text` (`:53`), `record_obligation_redaction` (`:85`), view `chat_erasable_obligations` (`:43`) |
| 14 | custom step labels | relabelled | 040 `erase_obligation_step_labels` (`:141`) |
| 15 | cached run outputs | nulled for the windows of the chat | 040 `erase_obligation_and_run_text`, second statement (`:77-82`) |
| 16 | memory index entries | `fact:` entries of erased facts; `obligation:` entries whose title changes | 026 `erase_memory_chunks_fact_erased` (`:162`), `_obligation_title` (`:189`) |
| 17 | memory pages | erased when a source is in `T` and **no other eligible source** remains | 007 `erase_memory_pages` (`:65`), `forget_connection_pages` (`:80`); the `/forget chat` page sweep (Python) |
| 18 | stored replies | blanked when `cited_json` holds `event:`, `note:`, `fact:` or `obligation:` of a reached row, a `reference:<host>/` prefix of a removed site, or an `mcp_call:<server>:` prefix of a forgotten server | 025 (`:84`, `:102`, `:119`, `:137`), 028 `erase_web_site_replies` (`:69`), 030 `erase_cited_replies_on_note_removal` (`:46`), 033 `erase_mcp_server_replies` (`:115`) |
| 19 | task actions | cancelled if `proposed`, `awaiting_approval` or `ready`; redacted (payload and preview NULL) in every state, the others keeping their state (`known_not_sent` included); when their evidence cites the event or their obligation is reached | 040 `erase_action_payloads` (`:108`) |
| 20 | unsent notices | every unsent `owner_answer` when **any** reply cites a reached row (F24: the condition never names the action); every unsent `owner_reply` (039, five triggers) and `briefing`/`briefing_item` (032) on **any** erasure; `forget_chat`'s broader sweep (every non-`dispatching` `owner_answer`) | the `UPDATE actions` of 025 (`:86`, `:103`, `:121`, `:139`), 028 (`:70`), 030 (`:47`), 033 (`:116`); 032 (`:22`); 039 (`:27`, `:39`, `:49`, `:60`, `:71`); `owner_profile.py:477-490` (Python) |
| 21 | staged sync copies | deleted by identity | 024 `erase_staged_copies` (`:14`) |
| 22 | calendar slots | deleted by event | 023 `erase_calendar_slots` (`:62`) |
| 23 | deletion manifest | one identity per `(connection, provider_id, revision)`: `event_erased` and `object_erased` lines, plus their principal twins when the directory knows the account | `retention.py:124-129` → `record_event_erased` (`deletion_manifest.py:554-587`) |
| 24 | cached work (D10) | context buffers, ready preparations, ready pages (`stale`, `page_json` NULL), specialist outputs | 006 `context_buffer_invalidate`, 007 `context_d4_derivatives`, 008 `context_specialist_derivatives`, fired by the epoch bump |

A note forget reaches: the note row and its history text (`notes.py:554-570`), history rows past the
caps and derivation rows of gone notes (`_prune_history`); every reply that cited the note (030
`:46`, F23); every unsent `owner_answer` if any reply cited it (F24); every unsent `owner_reply`
(039 `:71`); manifest lines `note_forgotten` and one `note_text_forgotten` per source event
(`deletion_manifest.py:629-647`). It does not reach the note's source message (MEM-1 security M1;
H5b).

### Design, fixed

1. **Rules have one place; the dry run reads it** (decided: D1 (a), F2, F8).
   - **Rules held in Python** become shared functions or one shared SQL fragment, called by the
     erasure and by the dry run. Same statements, same rows: a refactor, not a behaviour change.
     - `db/retention.py`: `provider_object_group(conn, ctx, event_id, connection_id,
       provider_id)` (the select of `_erase_group`); the body rule as one fragment,
       `UNSHARED_BODY` ("no retained event of the owner shares the hash"): the erasure keeps its
       single `DELETE ... WHERE ... AND NOT EXISTS (...)` statement built from it, and the dry run
       selects, chunked, the retained events that share each hash of `T` through the same fragment
       and subtracts `T` in Python; `obligations_reached(conn, ctx, event_id, row)` (the obligation
       select of `_staged_research_of`, which keeps its name and now calls it);
       `chat_event_ids(conn, ctx, connection_id, resource_id)` (the select of `erase_chat`); and
       one function for the owner-wide sweep of store 4.
     - `memory/conversation.py`: `owner_chat_event_ids(conn, ctx)` (the select of `forget_all`) and
       `sweep_owner_turns(conn, ctx, *, apply)` (the `DELETE` at `:960`, or its count).
     - `memory/owner_profile.py`: `sweep_profile_pages(conn, ctx, *, apply)` and
       `sweep_owner_answers(conn, ctx, *, apply)`, each holding its `WHERE` once; with `apply` it
       runs today's `UPDATE`, without it counts the same rows. Behaviour unchanged, including the
       broader answer sweep (every non-`dispatching` `owner_answer`).
     - `memory/notes.py`: `note_event_refs(conn, owner_id, note_id)` for the derivation read that
       `forget` runs twice (`:526-533`, `:541-548`); `_scrub_history` and `_prune_history` gain the
       same `apply` form, so the dry run counts exactly the history rows they blank or delete.
     - `ops/deletion_manifest.py`: `event_items(...)` and `note_items(...)`, the item lists that
       `record_event_erased` and `record_note_forgotten` build today, and `would_append(items)`, the
       "all already present" test `_append` makes (`:963-978`). The record methods call the first
       two; the dry run calls all three. A read; it never appends.
   - **The owner-task rule** is `chat_erasable_obligations` (DR1a-2). The dry run reaches it only
     through `obligations_reached`, which DR1a-2 part B proved equal to the triggers' selection on
     every 037 shape (`tests/integration/test_staged_research_origin.py`). No new SQL spells it.
   - **Rules held only in trigger SQL** that are more than an identity key move into two views in
     part A: the unsent-notice set (store 20, 13 triggers) and "a page's eligible sources" (store
     17, 2 triggers). The dry run reads the same views.
   - **Everything else is an identity key** the trigger already names (`event_id`, `seq`,
     `fact_supports`, `alias_sources`, `owner_note_derivations`, `skill_version_support`, the
     `(connection, provider_id, revision)` of a staged copy, a `cited_json` reference or prefix).
     The dry run follows the same keys. A key is not a rule (lessons: erase by identity).
2. **The reach is a closure, computed in `pa.db.erasure_reach` (new).**
   `reach_of_events(conn, ctx, targets) -> ErasureReach` takes the event IDs the erasure will mark
   (scope selector, then each group, then the staged research of the original events only, as
   `erase_event_body` does; no recursion) and follows stores 5 to 22 to a fixed point: facts, notes
   and obligations reached, then the replies, memory entries and actions that cite them, then F24's
   answer condition over every reached reference. `reach_of_note` and `reach_of_connection` do the
   same for their scopes. It keeps the **identities** of every reached row per store (never text),
   and counts only rows whose state will change (a task already titled `Source erased`, an already
   redacted action or an already erased fact is not counted again).
   - **Owner-wide stores count as the erasure really changes them** (F4): store 4 is every
     observation chunk and step snapshot of the owner when `T` is not empty, zero otherwise; store
     7 for `/forget chat` is every turn of the owner, orphans included; the two `forget_chat`
     sweeps count even when `T` is empty. **Empty** means every store counts zero.
   - `kept` holds what the scope touches but the rules keep, with the reason: owner tasks of the
     same chats (DR1a-2), texts shared with a retained message, pages that still rest on another
     eligible source, notices being dispatched (`dispatching` keeps its state).
   - **Vectors** are counted as `chunk_vectors` rows, one per chunk and vector generation: the rows
     the cascade deletes (F11).
   - **Set-based** (F11): every lookup binds identities in chunks of at most 500 (the
     `dropped_text_notes` precedent, `retention.py:410-412`) or takes a Python set difference; the
     number of statements grows only with the number of chunks. No `CREATE TEMP TABLE`: the reader
     runs with `PRAGMA query_only = ON` (`src/pa/db/connection.py:119`).
   - `read_back(conn, ctx, reach, scope) -> ReadBack` re-reads every kept identity and reports, per
     store, how many are still in their earlier state, and **re-runs the scope selector** (F5): any
     event of the scope that is still retained is reported as left, with the reason
     `stored_since_preview` when it was not in the reach.
3. **One read transaction, read-only, owner-scoped.** `Database.reader()` yields an autocommit
   read-only connection (`src/pa/db/connection.py:102`, `:119`, `:185-190`), so separate selects
   could see different snapshots. The dry run runs `BEGIN` on that connection, every select, then
   `COMMIT`: one WAL snapshot, which SQLite fixes at the first read, not at `BEGIN`. The test seam
   `after_first_select: Callable[[], None] | None` (keyword-only, default `None`) on the reach
   functions is called once, right after the first select, inside the transaction (F11). The dry
   run never takes `store.writer` and never attaches the manifest: it reads
   `store.deletion_manifest` as it is (F11). Every select binds `ctx.owner_id`. After the commit,
   outside any transaction: manifest membership through `would_append` (it reads a file) and the
   rendering. The erasure runs between the dry run's and the read-back's transactions, never inside
   one.
4. **Scopes, in `pa.ops.forget_preview` (new).** One function per owner act, each returning an
   `ErasurePreview`, plus a runner that previews again at confirm time, runs the **unchanged**
   erasure, and reads back:
   - `preview_forget_chat(store, ctx)` and `forget_chat_checked(store, ctx, profile)`;
   - `preview_erase_chat(store, ctx, chat_ref)` and its runner, for `exclude --forget`;
   - `preview_forget_note(store, ctx, note_id)` and its runner;
   - `preview_forget_connection(store, ctx, connection_id)`, a reader only (D6).

   `OwnerProfile` gains two thin methods, `preview_forget_chat(ctx)` and
   `forget_chat_checked(ctx)`, that delegate here, so `ConversationCommands` keeps its constructor
   and the transports that build it (`channel/inbound.py:316-319`, `cli/program.py:712`) do not
   change.
5. **Typed records, counts only.** `ErasurePreview` (frozen) holds the scope kind, a count per
   `ErasureStore` (a closed `StrEnum`, one member per store of the table plus `replies_deleted`,
   `digest_lines_shared` and `history_rows`), `kept` counts per `KeptReason`, `not_reached:
   tuple[NotReached, ...]`, the manifest state (`now`, `at_next_start`, `at_confirm` for a note
   forget, whose confirm opens the manifest and refuses without it), and when it was computed. No
   field is a string read from the database. `ForgetOutcome` holds the preview at confirm time, the
   `ReadBack` and `failure: ErrorCategory | None`.
6. **What cannot be reached is named, never counted as erased** (`NotReached`, closed):
   - `backups`: "backups made before now keep it until they rotate out (the newest 7 are kept, one
     a day by default); a restore erases it again from the deletion record" (audit #27; D4);
   - `telegram_copy` (`/forget chat`): the messages in Telegram itself;
   - `exports`: a memory export file is outside erasure (`memory_view.py:318-320` already says so);
   - `source_message` (note forget): the message the note came from stays (H5b offers it);
   - `held_confirmations` (AD-38 S12): changes held for a confirmation and app codes live in the app
     server's memory, which H1b purges on erasure. The runners take an optional seam
     `held: Callable[[ErasureScope], int] | None`; until H1b passes one, the preview names them and
     counts nothing;
   - **non-database state**, named: `chat_names` (the `ChatNames` file, which `exclude --forget`
     clears) and `bridge_log` (the bridge log, which an exclusion scrubs), never counted as rows;
   - `rebuilt_caches` (D10): work John cached before now is set aside and rebuilt;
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
     them. Send /forget chat confirm again to finish.`
   - **A typed result, not a string** (F3): `ConversationCommands.handle` returns
     `ConversationReply(text, refused, category)`. A failed confirm is a refusal **with its
     counts**: `channel/inbound.py` sends the text with `refused=True`, and `cli/local_channel.py`
     gives a `LocalResult` with the text and the category, instead of the category's fixed sentence.
     Part C.
   - **Telegram.** The preview and every after-report render under `PREVIEW_LIMIT = 1400` themselves,
     so `clip_reply` never cuts them. The worst case of a closed store set is measured and fits; the
     cut exists only as a guard: it drops whole store lines from the bottom of the store list and
     says `+N more lines not shown`, and it never drops the head, the not-reached line or the
     confirm line. Counts carry no personal text, so the preview is shown whatever the minimal-
     replies setting says (D8).
   - **Terminal.** The same text through `LocalOwnerChannel`. `cli/session.py:_forget` keeps its
     `y/N` prompt and sends `/forget chat confirm` on yes (`:550-578`). `cli/voice.py:700-703` splits
     the chat text at the confirm line; part C makes that split structural (the last line) instead of
     `" Send /forget chat confirm"`.
   - **App (R6, later).** `preview_parts(preview)` returns the S6 card parts, all `{"t": "fixed",
     "origin": null, "altered": false}`, and `preview_to_json(preview)` the view model. In an API
     session `/forget chat confirm` is held as a `command` confirmation item (APP-api-v1, "Named
     exception to R4, 2"); its card shows these parts. The route and the card are H1b's; the
     contract amendment is the orchestrator's.
8. **The confirm steps stay.** `/forget chat` and `/forget chat confirm` keep their grammar
   (`src/pa/channel/owner_router.py:170-174`). The confirm is not bound to the ask-time preview
   (D7): it previews again just before it runs, so a message stored in between is erased and
   counted, and the after-report states what happened.
9. **Sources of memory items (goal 1), in `pa.memory.source_labels` (new).**
   - **The provider display map moves** (F6): `SOURCE_NAMES` and `source_name`
     (`src/pa/cli/voice.py:70-88`) move into `pa.memory.source_labels`; `pa.cli.voice` imports and
     re-exports them, so its importers (`channel/commands.py:74`, `channel/bare_commands.py:34`,
     `appserver/views.py`, `cli/session.py`, `cli/views.py`) keep working unchanged. Nothing in
     `pa.memory` imports `pa.cli`.
   - `label_sources(conn, ctx, refs) -> tuple[SourceLabel, ...]` reads only `source_events`,
     `connections`, `source_retractions` and whether a body row exists; never a body, a handle or a
     chat name (D2). A `SourceLabel` is typed: `who` (`owner_chat`, `owner_command`,
     `own_message`, `contact_message`, `gone`), `interface` (H0's `interface_of` for owner chat
     turns), the provider's display name, the Brussels date of the source's own time (`anchor.at`,
     else `observed_at`), and `text_kept` (false when retention dropped the body, AD-31 section 3:
     "message text no longer kept"). Classification is by structure only: the `owner_command:chat:`
     prefix, the `owner_command:` prefix, `from_me`, the connection's provider. An erased,
     retracted, unknown or other-owner event is `gone`.
   - **Listing** (`john memory`, `/memory`): each note and profile line shows its labels after the
     ID (`#9e8d7c6b · from your message in Telegram, 2026-10-26 · evictable · <text>`), at most two
     and `and N more`. A pinned note shows both (F7): `#3fa2c1d0 · pinned · you stated it · <text>`
     with no source, `pinned · from your message ...` with one. Digest lines stay counts by kind,
     each with `from N chats, M messages, newest <date>`, and no digest text (AD-31 item 4).
     Owner-fact digest lines are the `facts` the app shows; they get the same summary.
   - **Export** (terminal only): each line gets its labels, escaped like the text.
   - **App later:** `MemoryEntry.sources` (a defaulted field, so `appserver/views.py:452-489` keeps
     working unchanged); the JSON field is a contract amendment.
   - The voice says the listing in chunks and keeps exact pieces; a chunk it cannot say is sent as
     code wrote it (`say_listing`, `memory_view.py:340-353`), so a label is never lost.
10. **Rules respected.** No regex, keyword or phrase list over the owner's or the model's words: the
    dry run and the labels read columns and prefixes code wrote. Typed failures: a store error in
    the dry run is `source_unavailable` and the owner gets that refusal, never a preview of zeros;
    an erasure that raises is reported with its category, its counts and the read-back; unexpected
    leftovers in a read-back are `verifier_failed`. No network, model or file I/O inside a
    transaction. No third-party text and no owner text in a preview or after-report.

### Firing order (decided: F1)

SQLite fires the triggers on one event most-recently-created first (the reviewer showed it in a
scratch database). Part A drops and recreates triggers, which makes them newer than every trigger
it leaves alone. So part A recreates **19 triggers in their original creation order**: 007's two,
025's four, 028, 030, 032, 033, 039's five (the 15 that read the views), then **040's four last**,
unchanged, reading `chat_erasable_obligations`.

- **Why 040's four.** Today 040's `erase_action_payloads` is the newest trigger on
  `source_events.retention`, so it fires before the notice triggers of 025, 032 and 039. A
  `notify_owner` row in `known_not_sent` whose evidence cites the erased event, or whose
  `obligation_id` is reached, ends `known_not_sent` and redacted (its `CASE` keeps that state), and
  the notice triggers then skip it (`redacted = 0` fails). If the notice triggers became newer, the
  same row would end `cancelled`. Recreating 040's four after them keeps today's order.
- **No other pair changes its outcome.** Recreating in the original order keeps every recreated
  pair's relative order. The pairs whose order flips are each a recreated trigger against an older-
  created trigger left alone on the same event:
  - `erase_memory_pages` and `forget_connection_pages` against the retention and connection
    triggers 010 to 039 they precede now: they write `memory_pages` only and read eligibility, which
    no sibling writes (a forgotten connection's sources are ineligible through `NEW.state` itself;
    bodies of other connections' retained events are never deleted). The epoch trigger's `stale`
    and their `erased` reach the same end state in either order (`context_d4_derivatives` touches
    only `ready` rows; the page triggers set `erased` from any state);
  - 025's reply triggers against 026, 029 and 030 on the same event (memory chunks, chat skills,
    notes): the first two write disjoint tables; 030 deletes notes, which fires the note-removal
    reply triggers nested. The reply-and-answer triggers are monotone: each cancels the unsent
    answers before it blanks a reply in its own body, so "all unsent answers are cancelled when any
    reply cites any reached reference" holds in every order;
  - 025's fact trigger against 026's `erase_memory_chunks_fact_erased`: disjoint tables.
  - `erase_conversation_turns` (025, left alone) stays older than 025's reply trigger, so the reply
    trigger still sees the reply before the turn's delete cascades to it.
- Part A's item A2 proves the creation order and the F1 rows on twin databases.

### Decisions

- **Decided, D1 (a).** Part A, migration 041: two views and the 15 triggers that hold those rules
  recreated to read them, plus 040's four recreated last (F1, F2). The alternative (a second, pinned
  copy of two rules) was not chosen.
- **Decided, D2.** A source label shows who, interface, provider and Brussels date, never a contact
  handle or a chat name.
- **Decided, D3.** Note forget is two steps: `/memory forget <id>` changes nothing and shows the
  preview (the replies it blanks, F23; the command replies it cancels, 039; the source message it
  does not reach); `/memory forget <id> confirm` forgets and reports. `MemoryAction.FORGET_CONFIRM`
  and one grammar line (`owner_router.py:221-227`); `/memory forget` moves to APP-api-v1's held list
  (contract amendment).
- **Decided, D4.** Backups are named with the rotation rule, not counted.
- **Decided, D5.** `john sources exclude <chat> --forget` previews and asks first (B3, with F9's
  order).
- **Decided, D6.** Connection forget: a reader and its test, no command.
- **Decided, D7.** The confirm is not bound to the ask-time preview.
- **Decided, D8.** The preview is shown whatever minimal replies says.
- **Decided, D9.** The preview counts F24's answer cancels as the triggers do, without a split.
- **[decision] D10. Cached work the context epoch invalidates** (store 24, new while folding the
  review in). Recommendation: name it in the preview as one uncounted line (`rebuilt_caches`:
  "work John prepared before now is set aside and rebuilt from what remains"), and have the
  read-back check that the owner's `context_versions.epoch` moved, which proves the three epoch
  triggers ran. No rule copied, no migration. Alternative: a third view in part A and the three
  epoch triggers recreated to read it, so the preview can count them; they fire on every write of
  the owner, so that is a wider change than this slice needs.

## Part A — integration-owner contract commit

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
   3. Drop and recreate the 19 triggers in the order of "Firing order":
      - **the 13 notice triggers** (025's four, 028 `erase_web_site_replies`, 030
        `erase_cited_replies_on_note_removal`, 032 `erase_unsent_briefing_notices`, 033
        `erase_mcp_server_replies`, 039's five): the `UPDATE actions` `WHERE` becomes `owner_id =
        <owner> AND action_id IN (SELECT action_id FROM unsent_owner_notices WHERE owner_id =
        <owner> AND template <op> <its templates>)` plus, for 025, 028, 030 and 033, the unchanged
        `EXISTS` over `cited_json`; the `SET` clauses (the `CASE`) and every other statement stay
        byte for byte;
      - **007's two page triggers**: their `NOT EXISTS` becomes `NOT EXISTS (SELECT 1 FROM
        memory_page_eligible_sources s WHERE s.owner_id = memory_pages.owner_id AND s.page_id =
        memory_pages.page_id)`;
      - **040's four**, last, byte for byte as 040 wrote them.
   4. No owner-task spelling (DR1a-2's policy test scans 041 and later).
2. **Tests in the same commit** (`tests/integration/test_migration_041.py`):
   1. **A1, effect equivalence (differential).** Twin databases seeded at 040 from one fixture; one
      stays at 040, one is migrated to 041. On both, the same erasures run as **raw SQL only**
      (lessons, 27 Nov): `UPDATE source_events SET retention = 'erased'`, an `INSERT INTO
      source_retractions`, an `INSERT INTO obligation_redactions`, `UPDATE fact_changes SET erased =
      1`, `DELETE FROM owner_notes`, `DELETE FROM web_sites`, `DELETE FROM mcp_servers`, `UPDATE
      connections SET state = 'forgotten'`. The rows of `actions` (state, `redacted`, payload,
      preview), `conversation_turns` and `memory_pages` (state, `page_json`) are identical. The
      fixture holds every template (`owner_answer`, `owner_reply`, `briefing`, `briefing_item`,
      another template), every state including `dispatching` and `confirmed`, a redacted row,
      another capability, another owner, and pages with zero, one and two eligible sources.
      *Catches: a recreated trigger that selects other rows.*
   2. **A2, firing order (F1).** The fixture also holds, for each template and each unsent state
      (`proposed`, `awaiting_approval`, `ready`, `known_not_sent`), a `notify_owner` row whose
      evidence cites the erased event and one whose `obligation_id` is reached; after the erasure
      the rows are equal on both twins (a `known_not_sent` one ends `known_not_sent` and redacted).
      In the 041 twin, `sqlite_master` lists the 19 triggers in the original relative order with
      040's four last. *Catches: a migration that silently changes which trigger wins.*
   3. **A3, recreated bodies.** Each of the 15 differs from its earlier body only in the replaced
      clause, and 040's four are byte-identical (the comparison of `test_migration_037.py:321`).
      *Catches: a dropped statement.*
   4. **A4, downgrade.** `tests/integration/test_schema_downgrade.py` passes with
      `schema_support.downgrade_newest` as it is. *Catches: an update path the DR1c tests cannot
      fake.*
   5. Schema snapshot tests updated for two views and 19 recreated triggers.
3. **Records.** `docs/delivery/status.md`: one dated line (commit, migration 041, gate counts). AD-38
   section 3 row H5a says "Contract: none": the orchestrator changes it to "migration 041 (two
   views)" when part A merges.

## Part B1 — reach and preview (`slice/h5a-reach-and-preview`)

**Start condition.** Part A merged; cut from a tip that contains `d8948a3`.

**Allowed paths:**

- `src/pa/db/retention.py`: the shared selections of design 1; `erase_event_body`, `erase_chat`,
  `_erase_group` and `_staged_research_of` call them. No change to what they select or write.
- `src/pa/db/erasure_reach.py` (new): `ErasureStore`, `KeptReason`, `ErasureReach`, `ReadBack`,
  `reach_of_events`, `reach_of_note`, `reach_of_connection`, `read_back`, and `REACH_OF_TRIGGER`
  (trigger name → `ErasureStore` or a named uncounted class, for the registry test).
- `src/pa/memory/conversation.py`: `owner_chat_event_ids` and `sweep_owner_turns`, used by
  `forget_all` (the hunk at `:932-961`).
- `src/pa/memory/owner_profile.py`: `sweep_profile_pages` and `sweep_owner_answers`, used by
  `forget_chat`; `preview_forget_chat` and `forget_chat_checked` (thin, delegating to
  `pa.ops.forget_preview`).
- `src/pa/memory/notes.py`: `note_event_refs` and the `apply` form of `_scrub_history` and
  `_prune_history` only.
- `src/pa/ops/deletion_manifest.py`: `event_items`, `note_items` and `would_append` only; the
  record methods call the first two.
- `src/pa/ops/forget_preview.py` (new): `NotReached`, `ManifestState`, `ErasureScope`,
  `ErasurePreview`, `ForgetOutcome`, the scope functions and runners of design 4, `render_preview`,
  `render_outcome`, `preview_parts`, `preview_to_json`, `PREVIEW_LIMIT`.
- `docs/delivery/traceability.toml`: the `H5a` entry only.
- Tests: new `tests/integration/test_forget_preview.py`, `tests/integration/test_forget_preview_world.py`
  (the rich world and the oracle), `tests/integration/test_forget_preview_scale.py` (item 17),
  `tests/unit/test_forget_preview_render.py`, `tests/policy/test_erasure_reach_registry.py`; helpers
  appended to `tests/integration/conversation_support.py`.

**Frozen contracts consumed:** `pa.core` unchanged (`ErrorCategory`, `TrustedContext`,
`RetentionState`, `OwnerInterface`); migrations up to 041; `erase_event_body`'s order (commit,
checkpoint, then manifest lines); `OwnerNotes.forget`'s write-ahead order; `clip_reply` and
`MAX_REPLY_CHARS`; `dropped_text_notes`.

**Forbidden:** a migration, core type or `uv.lock` change (stop and report); any change to what an
erasure selects or writes, its transaction boundaries or its order; fixing F23, F24 or #30;
attaching or appending to the manifest from the dry run; `pa.memory.source_labels`,
`ops/memory_view.py` and `web/cli.py` (B2, B3); every channel and CLI path (C); `ops/runtime.py`,
`src/pa/app.py`, `src/pa/appserver/`; a regex, keyword or phrase list over owner or model words;
reading a body, a handle or note, digest or reply text; live calls and GPU runs.

## Part B2 — memory sources (`slice/h5a-memory-sources`)

**Start condition.** None beyond a tip that contains `b1156a2` (`interface_of`); it needs neither A
nor B1 and runs beside them.

**Allowed paths:**

- `src/pa/memory/source_labels.py` (new): `SOURCE_NAMES` and `source_name` (moved), `SourceLabel`,
  `label_sources`.
- `src/pa/cli/voice.py`: the import and re-export of `SOURCE_NAMES` and `source_name` only.
- `src/pa/ops/memory_view.py`: `MemoryEntry.sources` (defaulted), `_label`, the listing, the digest
  summary, the export; `counts` unchanged; the forget path unchanged (C).
- Tests: new `tests/integration/test_memory_sources.py`; **edited on purpose** (F7):
  `tests/unit/test_memory_view.py:40` and `:153` (the listing literal and the dropped-entry line),
  `tests/integration/test_john_memory_cli.py:49` (the label assertion); appended to
  `tests/unit/test_memory_view.py` and `tests/integration/memory_view_support.py`.

**Forbidden:** as B1, plus every B1 path.

## Part B3 — `exclude --forget` (`slice/h5a-exclude-forget`)

**Start condition.** B1 merged.

**Allowed paths:** `src/pa/web/cli.py` (`_run_chats_command`, `_forget_chat`, the `exclude` parser's
`--yes`); `src/pa/ops/sources.py` (`resolve_chat(data_dir, wanted) -> ChatRow`, the read-only match
that `set_chat_excluded` now calls); tests appended to `tests/integration/test_sources_command.py`.

**Design (decided: D5, F9).** The order is:
1. resolve the chat reference, read-only (`resolve_chat`; an unknown or ambiguous reference keeps
   today's refusal and nothing else happens);
2. take the instance lock (`web/cli.py:219-225`); when `john run` holds it, answer the existing
   "john run is running; stop it first" for the preview and the erasure alike, and change nothing;
3. under that lock, open the store and print `preview_erase_chat` for every WhatsApp connection;
4. ask through `_confirmed` (`web/cli.py:148-169`; `--yes` skips it; no terminal and no `--yes`
   gives `NO_TERMINAL`);
5. on yes, still under the same lock: exclude the chat (`set_chat_excluded`), erase it through the
   runner, clear `ChatNames`, print the after-report;
6. on no, print "Nothing was changed." The exclusion list, the bridge log and the database are
   unchanged.

`_run_chats_command` gains the `read` and `interactive` parameters `run_sources_command` already has
(`web/cli.py:236-243`). `exclude` without `--forget` keeps today's flow.

**Forbidden:** as B1, plus every B1 and B2 path.

## Part C — commands in three interfaces (`slice/h5a-forget-commands`)

**Start condition.** B1 and B2 merged (TV2-a is merged).

**Allowed paths:**

- `src/pa/channel/commands.py`: `ConversationCommands.handle` (its two forget arms) and
  `ConversationReply`;
- `src/pa/channel/conversation_text.py`;
- `src/pa/channel/owner_router.py`: `MemoryAction.FORGET_CONFIRM` and its grammar line (D3);
- `src/pa/channel/inbound.py` and `src/pa/cli/local_channel.py`: carrying `ConversationReply`'s
  text, refused flag and category to the reply, nothing else (F3);
- `src/pa/ops/memory_view.py`: the two-step forget;
- `src/pa/cli/session.py` (the `y/N` of `john memory forget`), `src/pa/cli/program.py`
  (`_memory_line` for the confirm form), `src/pa/cli/voice.py` (the forget branch at `:700-703` and
  the help detail at `:449-458`), `src/pa/cli/parser.py` (the forget hint at `:190`, only if the
  confirm form needs it);
- tests: `tests/integration/test_command_parity.py`, `tests/unit/test_owner_router.py`,
  `tests/unit/test_cli_voice.py`, `tests/integration/test_telegram_memory_command.py`,
  `tests/unit/test_memory_view.py`.

**Design:** `FORGET_ASK` answers `render_preview(profile.preview_forget_chat(ctx))`;
`FORGET_CONFIRM` answers `render_outcome(profile.forget_chat_checked(ctx))` as a
`ConversationReply` whose `refused` and `category` come from the outcome's failure. An empty reach
answers `NO_CHAT_FORGET_TEXT`, and a confirm on an empty reach says nothing changed. The memory
view's `forget` answers the note preview; `forget_confirm` runs and reports.

**Forbidden:** as B1, minus the paths above.

### Overlap checks

| Slice | Its paths | Shared with H5a | Resolution |
|---|---|---|---|
| TV2-a (merged at `d8948a3`) | `obligations/service.py`, `channel/commands.py`, `owner_router.py`, `edit_confirm.py`, `tap_handler.py`, `notifications.py`, `inbound.py`, `agents/chat_tools.py`, `cli/session.py`, `cli/program.py`, `cli/views.py`, `cli/voice.py`, `cli/parser.py`, `test_command_parity.py` | C: `commands.py`, `owner_router.py`, `inbound.py`, `cli/session.py`, `cli/program.py`, `cli/voice.py`, `cli/parser.py`, `test_command_parity.py`; B2: `cli/voice.py` (an import only) | merged; C builds on it |
| H0 (merged at `b1156a2`) | `pa.core` (`OwnerInterface`), `memory/conversation.py` constants and `interface_of` (`:106-123`), APP-api-v1 | `memory/conversation.py`, another hunk | consumed |
| H1a (later) | `ops/runtime.py` (ask), `memory/conversation.py` (question selection), `agents/chat_context.py`, `appserver/api.py` | `memory/conversation.py` (H5a: `forget_all` only) | the second to merge resolves one hunk |
| H1b (later) | `channel/edit_confirm.py`, `tap_handler.py`, `web/`, `appserver/` | none; H1b passes the `held` seam and consumes `preview_parts` | contract amendment below |
| H2a (later) | `cli/lazy_ask.py`, `cli/ask.py`, `appserver/auth.py` | none | — |
| H4a (briefed) | `obligations/trail.py`, `channel/commands.py`, `cli/views.py` | `channel/commands.py` (C: `ConversationCommands` only) | different classes; the second to merge resolves |
| H5b (later) | `memory/notes.py`, `agents/chat_tools.py` | `memory/notes.py` (B1: `note_event_refs` and the history helpers' `apply` form) | H5a merges first; H5b uses `preview_forget_note` and the event-erasure preview |
| MEM-1 (merged) | read lanes, `memory/digest.py` reader | none | the digest summary uses `digest_items`, unchanged |

## Orchestrator contract

- **Part A:** migration 041, the two views and 19 recreated triggers, with its tests. If another
  contract takes 041 first, renumber.
- **AD-38:** section 3 row H5a changes from "Contract: none" to "migration 041 (two views)" when
  part A merges.
- **Later, with H1b or an APP slice (not part of H5a):** amend `docs/slices/APP-api-v1.md`:
  `sources` on `GET /api/v1/memory` notes (from `MemoryEntry.sources`), the forget preview view
  model (`preview_to_json`) and the card `preview` parts of the held `/forget chat confirm` item
  (`preview_parts`); move `/memory forget` from "not held" to a held `command` item (D3); the
  `held` seam for S12.
- **Records:** the `H5a` traceability entry (each part updates it); a status line per part.

## Acceptance behaviour

Each item maps to a test and names the defect it catches. Fixtures are synthetic. Part A's items
are A1 to A4 above.

The **rich world** is one helper used by B1's items: two owners, each with owner chat turns stored
from Telegram, the terminal (`CLI_CHAT_ID`) and the app (`APP_CHAT_ID`); replies citing events,
notes, facts, obligations, a `reference:<host>/` page and an `mcp_call:<server>:` answer; notes,
profile lines and digest lines (one resting on chats A and B, one on B only) with history rows past
the caps; facts and aliases with supports; profile pages and a page with two sources; an extracted
task in the control chat, two owner tasks and a WhatsApp task with custom steps and cached run
output; staged research; actions of every template and state, including `dispatching`; personal
chunks with vectors in two generations, observation chunks and step snapshots; a trusted web site;
quarantine rows, staged sync copies and a calendar slot; two messages in different chats with the
same text; owner B with the same content hashes, chat IDs and note text.

*B1: reach and preview*

1. **Store by store.** For each scope (`/forget chat`, `erase_chat` for chat A, a note forget, a
   connection forget), the preview's count per `ErasureStore` equals the rows that changed in that
   store when the real erasure then runs. The oracle is independent of the dry run's SQL (F10):
   owner-scoped snapshots of every table before and after, compared row by row, through a fixed
   map in the test:
   - `source_events` → `messages` and `staged_research` (by provider prefix); `source_bodies` →
     `message_texts`; `sync_quarantine` → `quarantine_rows`; `retrieval_chunks` by corpus →
     `chunks`, `observation_chunks`, `memory_entries`, `reference_chunks`; `chunk_vectors` →
     `vectors`; `workflow_step_snapshots` → `page_regions`; `retrieval_documents` →
     `evidence_index_rows`; `conversation_turns` → `turns`, `replies_deleted`, `replies_blanked`;
     `fact_changes` → `facts`; `identity_aliases` → `aliases`; `owner_notes` by kind → `notes`,
     `profile_lines`, `digest_lines`; `owner_note_history` → `history_rows`; `chat_skills` →
     `chat_skills`; `skill_pointers` → `skills_suspended`; `obligations` → `tasks_redacted`;
     `obligation_steps` → `step_labels`; `runs` → `run_outputs`; `memory_pages` → `pages_erased`;
     `actions` → `actions_cancelled` and `actions_redacted` by template; `sync_staged_events` →
     `staged_copies`; `calendar_slots` → `calendar_slots`; `web_sites` → `web_sites`;
   - excluded, each with its reason in the test: the two FTS tables (they mirror their content
     tables), `owner_note_derivations`, `chat_skill_derivations`, `chat_skill_history`,
     `obligation_redactions`, `skill_activation_audit`, `skill_catalog_heads` (bookkeeping without
     text), `context_versions` and the store-24 tables (D10: named, not counted).

   **Non-vacuity:** every `ErasureStore` is non-zero for at least one scope. **Negative control:**
   the same test with one count of one store raised by one fails. *Catches: a preview that drifted
   from the erasure; the "selects too widely" class (F1, F23, F24) hidden from the owner; an oracle
   that passes on an empty world.*
2. **Owner tasks kept.** `/forget chat` counts the extracted task as redacted and the two owner tasks
   under `kept` (`owner_task`), and afterwards they keep their titles. Erasing the owner-task event
   itself counts that task as redacted. *Catches: a second, diverging owner-task rule.*
3. **Another owner, through every sweep.** Owner B's rows are never counted and are byte-identical
   after owner A's erasure, with identical content hashes, chat IDs, note text and reply
   references, including B's turns, profile pages, unsent answers, observation chunks and step
   snapshots (the owner-wide sweeps). *Catches: a sweep or selection without the owner bound.*
4. **Shared digest line.** The A+B line is counted once under `digest_lines` and once under
   `digest_lines_shared`, and is removed by the chat A erasure (AD-31 clarification 5). The B-only
   line is neither counted nor removed. *Catches: double counting; a per-chat precision the trigger
   does not have.*
5. **Shared text.** The message in chat A whose text a retained message in chat B shares is counted
   under `kept` (`shared_text`), its body row survives, and the after-report says so. *Catches: an
   overclaim of text removal (lessons: erase by identity).*
6. **Half-way failure.** `erase_event_body` patched to raise `PaError(SOURCE_UNAVAILABLE)` on the 3rd
   of 5 owner chat messages, and separately `sqlite3.OperationalError`: the outcome's failure is
   `source_unavailable`; it says 2 erased and 3 still stored; its read-back counts equal the
   database; a second run finishes and reads back zero. *Catches: a "Done" after partial work; an
   empty success.*
7. **A message arriving mid-erasure (F5).** A patch commits a new owner chat message after the 2nd
   of 5 erasures: the read-back reports it as left (`stored_since_preview`) and the after-report
   says to send the confirm again; the second run erases it. *Catches: a read-back that only
   re-reads what it previewed.*
8. **Read-back.** After each scope's erasure, every store reads back zero except the `kept` reasons,
   which are reported with their reason, and the owner's epoch moved (D10). Negative control: an
   identity the erasure never touches, put into the reach by the test, reads back as left and the
   outcome is `verifier_failed`. *Catches: a read-back that always says zero.*
9. **Crash between preview and erasure.** The preview leaves the database file, its WAL contents
   and the manifest byte-identical; an exception injected in the runner after the confirm-time
   preview and before the erasure changes nothing; the next confirm runs and reads back zero.
   *Catches: a preview that writes, or a runner that half-starts.*
10. **Empty reach (F4).** With no chat message, no turn, no unsent answer and no profile page, the
    reach is empty and the answer is `NO_CHAT_FORGET_TEXT`. Each of these alone makes it non-empty
    and is counted, then reached and read back as zero: an orphan owner turn (a raw fixture row), an
    unsent `owner_answer`, a profile page. *Catches: "nothing to erase" while the sweeps would
    still change rows.*
11. **Backups named.** With `create_backup` taken before the erasure, the backup file (opened read-
    only) still holds the erased message's body; the preview and the after-report name `backups` as
    not reached and never count them as erased. *Catches: "erased" claimed for copies that keep the
    text (audit #27).*
12. **One snapshot.** Through `after_first_select`, a second connection commits a new owner chat
    message right after the first select: the preview is the state before that commit in every
    store. *Catches: counts read from two states.*
13. **Read-only, no manifest attached.** The dry run and the read-back run with `store.writer`
    replaced by a stub that raises; both succeed. On a store opened without a manifest (the
    terminal's), `store.deletion_manifest` is still `None` after a preview, and the preview says
    `at the next start`. *Catches: a "dry run" that writes, takes the one writer or attaches the
    manifest.*
14. **Counts only.** The rich world's bodies, notes, digest lines, replies, task titles, handles and
    chat IDs carry sentinel strings; no sentinel appears in `render_preview`, `render_outcome`,
    `preview_parts` or `preview_to_json`; `ErasurePreview` and `ForgetOutcome` hold no `str` read
    from the database (checked over their fields). *Catches: third-party or erased text in a
    preview.*
15. **Typed failures.** A dry run on a store whose reader raises `sqlite3.OperationalError` gives
    `source_unavailable` and no preview text; an unknown note keeps today's not-found reply; a note
    forget in personal mode with no manifest previews with `at_confirm` and its confirm keeps
    today's `_NO_MANIFEST` refusal. *Catches: a failed count shown as zeros.*
16. **Manifest predicate.** On a manifest fixture with identities absent, fully present and partly
    present (an `event_erased` line without its `object_erased` line), `would_append(event_items(...))`
    agrees with whether `record_event_erased` then appends, identity by identity; the preview counts
    exactly those. After a terminal erasure and a reopen, `reconcile_manifest` lists them. *Catches:
    a promise of a record that is not written, or a count of lines already there.*
17. **Scale (F11).** A 10,000-message owner chat: the preview's statement count, measured with
    `sqlite3.Connection.set_trace_callback`, is at most `k + c × ceil(n / 500)` with `k` and `c`
    recorded in the report, so it grows only with the chunks; no `CREATE TEMP` statement runs; the
    preview takes under 5 s locally (any CI relaxation lives only in `tests/conftest.py`, keyed on
    `CI=true`). *Catches: a per-message query loop; a temp table the `query_only` reader refuses.*
18. **Telegram limit.** The worst-case preview and the worst-case after-reports (success, partial,
    failed; every store at 9,999,999, every not-reached item) are each at most `PREVIEW_LIMIT`, and
    `PREVIEW_LIMIT <= MAX_REPLY_CHARS`; `clip_reply` returns each unchanged. With a tiny injected
    limit the head, the not-reached line and the confirm line stay, whole store lines go from the
    bottom, and `+N more lines not shown` states N. *Catches: `clip_reply` cutting the confirm
    line; a silent cut.*
19. **Minimal replies.** With minimal replies on, the preview is the same text. *Catches: a confirm
    made unseen.*
20. **No behaviour change.** The shared functions return what the inline SQL returned on the rich
    world (the earlier SQL kept in the test as the oracle), and these suites pass unchanged:
    `test_migration_037.py`, `test_migration_040.py`, `test_migration_041.py`,
    `test_staged_research_origin.py`, `test_memory_recall_erasure.py`, `test_erasure_followups.py`,
    `test_erasure_staged_identity.py`, `test_intake_erasure.py`, `test_workflow_erasure.py`,
    `test_profile_citation_erasure.py`, `test_deletion_manifest.py`, `test_body_retention.py`,
    `test_excluded_chat_retention.py`, `test_conversation_log.py`, `test_retraction.py`,
    `test_backup_restore.py` (restore), `test_gmail_bulk_filter.py` and
    `test_gmail_filter_hardening.py` (integration and contract; the mail filter's retractions),
    `tests/policy/test_owner_task_rule_boundaries.py`. *Catches: a refactor that changes what an
    erasure reaches.*
21. **Trigger registry (policy).** Every trigger in a freshly migrated schema (`sqlite_master`) that
    fires on an update of `source_events` (17 on `retention`, plus `retrieval_event_update` and
    `context_source_events_update`), on `connections.state` or `connections.generation`, on a
    `source_retractions` insert, an `obligation_redactions` insert, `fact_changes.erased`, an
    `owner_notes` delete, a `web_sites` delete (028), an `mcp_servers` delete (033), or
    `context_versions.epoch` (006, 007, 008) is a key of `REACH_OF_TRIGGER`, mapped to a counted
    store or to a named uncounted class (`rebuilt_caches`, D10; the epoch counter itself), and every
    key exists. *Catches: a later migration adding an erasure the preview does not count.*
22. **Connection scope.** `preview_forget_connection` on the rich world equals the oracle diff of
    `set_connection_state(..., FORGOTTEN)`, including the web site's removal and 028's work: the
    replies that cited `reference:<host>/` blanked and, by F24, every unsent answer cancelled.
    *Catches: a connection reach that forgets the owner-wide corpora and 028.*
23. **DST in reports.** The after-report on 25 Oct 2026 uses Europe/Brussels dates.

*B2: memory sources*

24. **Labels, 25 Oct 2026.** A note from an owner Telegram message sent 2026-10-24T22:30Z reads
    `2026-10-25`, one sent 2026-10-25T00:30Z and one sent 2026-10-25T01:30Z (02:30 CEST and 02:30
    CET) both read `2026-10-25`, and one sent 2026-10-25T23:30Z reads `from your message in
    Telegram, 2026-10-26`; terminal and app turns read `in the terminal` and `in the app` (H0
    `interface_of`); a digest line from a contact's WhatsApp message reads `a contact's WhatsApp
    message`; a `from_me` WhatsApp message reads `your WhatsApp message`; a source whose body
    retention dropped adds `text no longer kept`; three sources show two and `and 1 more`.
    *Catches: UTC dates, a fixed offset, owner/contact confusion, the note's own date shown as the
    source's.*
25. **Labels never read text.** With `EventRepository.get_body` and every body read patched to
    raise, labels still render; an erased, a retracted, an unknown and another owner's event all
    read `a source that is gone`. *Catches: a label that resurrects or leaks a source.*
26. **Digest summary and export.** The listing shows each digest kind with `from N chats, M
    messages, newest <date>` and no digest text, `with_whom` or `when`; the export lines carry
    labels, escaped. *Catches: digest text in the listing (AD-31 item 4).*
27. **Pinned and the edited pins (F7).** A pinned note with no source shows `pinned · you stated it`;
    a pinned note with a source shows `pinned` and its label. `tests/unit/test_memory_view.py:40`
    and `:153` and `tests/integration/test_john_memory_cli.py:49` are changed to the new labels and
    say so in the report. *Catches: a label change that leaves old pins asserting the old text.*
28. **No `memory` → `cli` import (F6).** No module under `pa.memory` imports `pa.cli`;
    `pa.cli.voice.source_name is pa.memory.source_labels.source_name`; the importers of
    `source_name` render the same names as before. *Catches: a layering inversion.*

*B3: `exclude --forget`*

29. **Order and answers (F9).** The preview prints before anything changes; `n` leaves the
    exclusion list, the bridge log, `ChatNames` and the database unchanged; `y` excludes, erases
    and prints the after-report under one lock; `--yes` skips the question; no terminal and no
    `--yes` gives `NO_TERMINAL` and changes nothing; an unknown or ambiguous reference is refused
    before the lock. *Catches: an exclusion or erasure before the owner saw it.*
30. **Lock held.** With the instance lock held (as `john run` holds it), `exclude --forget` answers
    "john run is running; stop it first", shows no preview and changes nothing, files included.
    *Catches: a preview read beside a running supervisor, or an exclusion written without the
    erasure.*

*C: commands in three interfaces*

31. **`/forget chat` in three interfaces.** The same preview text and the same after-report from
    Telegram (`InboundLoop`) and the terminal (`LocalOwnerChannel`), added to
    `test_command_parity.py`. *Catches: two products (AD-38 R4).*
32. **Failure counts reach the owner (F3).** A confirm that fails half-way sends, in Telegram, the
    after-report text with its counts as a refusal (not the category's fixed sentence), and gives
    the terminal a `LocalResult` with that text and the category. *Catches: counts lost between
    the runner and the transport.*
33. **Terminal flow.** `john forget chat` shows the preview lines, asks `y/N`, and on yes shows the
    after-report; `cli/voice.py` keeps every preview line and drops only the confirm line.
    *Catches: a voice rewrite that hides the counts.*
34. **Note forget, two steps (D3).** `/memory forget <id>` changes nothing (rows identical) and
    previews the note, the replies it blanks, the unsent answers and command replies it cancels, and
    the source message it does not reach; `/memory forget <id> confirm` forgets and reads back; a
    forwarded or quoted confirm is refused like every command. *Catches: a forget that runs on the
    first line; F23 hidden.*

**Check commands (each part runs its own subset, then the full gate once at merge):**

```powershell
uv run ruff check . ; uv run ruff format --check . ; uv run pyright ; uv run pyright --pythonplatform Windows
uv run pytest tests/unit tests/policy tests/contract -q
uv run pytest tests/integration -q -k "forget or erasure or retention or deletion or memory_view or memory_sources or john_memory or sources_command or conversation_log or migration_037 or migration_040 or migration_041 or staged_research or profile_citation or body_retention or schema_downgrade or retraction or backup_restore or gmail_bulk_filter or gmail_filter or command_parity or telegram_memory"
uv run pytest tests/integration -q   # once, before reporting: shared erasure paths (D4.13 lesson)
```

Gate on exit codes, never on piped output (lessons).

**Evidence required:** test names per item; the real command tails with exit codes; for item 1 the
scope × store table with the preview count and the oracle count side by side; the measured `k` and
`c` of item 17 and its time; the measured worst-case lengths of item 18; the list of files changed.

**Out of scope / follow-ups:**

- F24 (correlate the answer cancel with the answer's own turn) and F23 (eviction blanks replies):
  the preview makes both visible; fixing them changes erasure.
- Audit #30: erasing a big chat in one transaction or in batches, with one checkpoint.
- Audit #27: scrubbing or encrypting backups; #28 (Gmail search text after retention); #29's
  remainder (MCP servers are not in the manifest).
- A facts listing in the memory view (only digest owner-fact lines are shown, as counts).
- Chat names in labels (D2's alternative).
- The chat `memory` tool's note forget and the held-edit confirm (H5b).
- The app's routes and screens for sources and the preview, and the S12 purge itself (H1b, APP
  slices, contract amendment).

## Implementer report

- Slice / branch / base → head commit:
- Files changed:
- Contracts consumed / changes requested:
- Commands run (real output tails):
- Acceptance evidence (item → test):
- Failure cases covered / not covered:
- Limitations, assumptions, open questions:

### Implementer report, Part B1 (branch `slice/h5a-b1-erasure-reach`, base `8f770e3`)

- **Slice / branch / base:** H5a part B1, `slice/h5a-b1-erasure-reach`, cut from `8f770e3` (integration/teacher-improvements with Part A).
- **Files changed:** `src/pa/db/retention.py` (shared selections; `erase_chat`, `_erase_group`, `_staged_research_of` call them); `src/pa/db/erasure_reach.py` (new: stores, reach functions, read-back, `REACH_OF_TRIGGER`); `src/pa/ops/forget_preview.py` (new: previews, checked runners, renderers, app models); `src/pa/memory/conversation.py` (`owner_chat_event_ids`, `sweep_owner_turns`, the `forget_all` hunk only); `src/pa/memory/owner_profile.py` (the two sweeps, two thin methods); `src/pa/memory/notes.py` (`note_event_refs`, `apply` form of the history helpers, `OwnerNotes.forget_history`); `src/pa/ops/deletion_manifest.py` (`event_items`, `note_items`, `would_append`); `docs/delivery/traceability.toml` (H5a); tests `tests/integration/forget_world.py`, `test_forget_preview_world.py`, `test_forget_preview.py`, `test_forget_preview_scale.py`, `tests/unit/test_forget_preview_render.py`, `tests/policy/test_erasure_reach_registry.py`.
- **Contracts consumed / changes requested:** none to `pa.core`, migrations, `uv.lock` or policy. Two deviations: (1) `preview_forget_note(store, ctx, notes, note_id)` takes the `OwnerNotes` instance and `OwnerNotes.forget_history` is a new public method, because `tests/policy/test_evaluation_closure.py` forbids modules reachable from `pa.evaluation` from importing `pa.memory.notes`, and `OwnerProfile` reaches `forget_preview`; part C passes its `OwnerNotes`. (2) A note preview counts only the manifest identity line; the per-source text lines need the note's text, which B1 may not read. Store row 20 is counted as Part A's implementer said (032 cancels briefings on event erasure only).
- **Acceptance evidence:** measured scale constants K = 15, C = 21 (435 statements for 10,000 messages, about 1 s; a quadratic set rebuild found by that test cost 7.7 s before the fix); worst-case lengths over 60 cases: preview 1,289, success 1,259, partial 1,293, arrived 1,310, verifier-failed 1,341 characters, limit 1,400. Item-to-test names are in the implementer's report message.
- **Failure cases covered / not covered:** all in the brief's list; not covered: the minimal-replies path through the transports (part C).
- **Limitations:** unsent actions aimed at a forgotten connection (trigger 020) are a named uncounted class; the firing order inside one erasure is replayed in memory and confirmed by the oracle on the world; within a provider object revision order is assumed to be update order; task titles and due labels are compared inside SQL to decide "will change", never returned; `pa.db.erasure_reach` repeats the `pa_research:` prefix (a test pins it).

#### Review fixes (Part B1, second commit)

- **1 No "erased" without a read-back:** `render_outcome` says "Could not check afterwards" and prints no number when the read-back did not run; `erased_messages` is `None` then and for a note; a note report says "Forgot 1 note" or "1 note still stored", never messages. Tests: `test_without_a_read_back_the_report_says_so_and_prints_no_number`, `test_a_note_report_never_prints_message_counts`, the unit render tests.
- **2 Skill versions:** `ErasureStore.SKILL_VERSIONS` (key `(name, version)`, read-back `state <> 'erased'`) filled from `skill_version_support`; `skill_versions` is in the oracle map; `learning_events` is named bookkeeping (excluded table caused by `SKILL_VERSIONS`); the world holds validated, inactive versions that cite erased events.
- **3 Always run the erasure:** `_run` calls the erasure even when the preview is empty; `test_the_erasure_runs_again_even_when_the_second_preview_is_empty` (erasure and `checkpoint` called).
- **4 Manifest:** an unreadable record turns the lines into "at the next start" and the erasure still runs; `would_append` sets `_reading_only` so a refresh never writes the high-water mark (`test_a_preview_never_writes_the_manifest_high_water_mark`, with a control that a plain refresh does backfill; `test_an_unreadable_manifest_does_not_stop_a_forget`).
- **5 Oracle holes:** `test_the_oracle_maps_or_excludes_every_owner_table` and `test_an_excluded_table_changes_only_by_cascade_or_not_at_all`; `EXCLUDED_TABLES` is a dict of reason and causes, each change must have a non-zero mapped cause (or the connection forget itself).
- **6 Negative control:** `compare_counts` is the one comparison; the control raises CHUNKS by one and gets `{CHUNKS: (n+1, n)}`.
- **7 Connection scope:** trigger 020's cancels are counted under `ACTIONS_CANCELLED` (read-back predicate: no longer unsent); the world has an unsent and a settled action aimed at the connection; a read-back test with the exact kept reasons (`{dispatching: 2}`).
- **8 `_NO_MANIFEST`:** `forget_note_checked` in personal mode with no manifest raises a typed `source_unavailable` before anything changes (`test_personal_mode_without_a_manifest_refuses_a_note_forget_and_changes_nothing`).
- **9 Wording and fit:** "Checked afterwards: everything listed above is gone."; aliases are labelled "handles"; `render_outcome(outcome, again=...)` with `AGAIN_CHAT`; `_fit` drops the least consequential lines first (search, chat, messages, memory, tasks, unsent, sites, record) and raises when the fixed part cannot fit; a test passes every confirm and again string beside the worst case of every scope; the docstring about `pa.memory` imports names the real reason.
- **10 Store and channel:** `OwnerNotes.store` accessor; notes from another store are refused (`invalid_input`); every module-level preview and runner calls `require_owner_channel`.
- **11 Cost:** research IDs are worked out once per chat and per cited event.
- **12 Tests:** item 12 compares every identity of every store; item 14 renders all four scopes (preview and outcome); `K` is 25 and `C` 24 against a measured 15 and 21, and the scale time bound uses the existing `time_factor` fixture of `tests/conftest.py` (3 on `CI=true`; no conftest change was needed); oracle equality at 500 and 501 events; `unknown` actions in the world.
- **13 Traceability:** Part A is stated as merged at `8f770e3`.
- **Commands (real tails, one group at a time):** `ruff check .` exit 0; `ruff format --check .` 1147 files already formatted; `pyright` 0 errors; B1 files plus the registry: `136 passed`; `tests/integration -k "erasure or forget or retention or retract or notes or memory or deletion_manifest or skill"`: `961 passed, 2 skipped`; `tests/unit tests/policy`: `1 failed, 7094 passed` (the failure was an `owner_visible=True` literal in the new refusal, removed; `test_owner_visible_errors` plus the preview tests then `83 passed`). The contract group was skipped as asked.

#### Review fixes, round 2 (Part B1, third commit)

- **Skill versions shown:** "skill versions" is in the memory group; `test_every_counted_store_is_named_by_some_group` fails when a counted store has no line; `test_a_surviving_skill_version_is_named_in_the_report`.
- **Excluded-tables oracle not vacuous:** the world now holds rows in `obligation_events`, `obligation_links`, `window_events`, `event_routes`, `sent_messages`, `owner_command_receipts`, `source_retractions`, `feedback_receipts` and `mcp_servers` (the retraction is seeded before the actions, because a retraction cancels every unsent notice). The test asserts the tables with no row before the erasure are exactly `UNSEEDED` (33, each with a reason: written only by the erasure trigger, or too heavy to seed), so those read as unchecked; every other excluded table held rows.
- **Edge reports:** an empty preview whose erasure raised says "the erasure could not finish" (no "0 of 0"); an empty preview with messages arriving afterwards opens with "After the erasure (date):", not "Erased on".
- **No report lost after the data is gone:** `check_report_strings(kind, confirm, again)` renders the worst case of the scope with the caller's lines and raises `invalid_input` before anything runs; every preview takes `confirm=` and every `*_checked` runner `confirm=` and `again=`. `test_a_too_long_report_line_refuses_before_any_row_changes` (all four previews and three runners, rows unchanged).
- **Contact names:** `NotReached.CONTACT_NAMES` ("names you confirmed") in the chat, chat-of-source and connection scopes, pinned in a render test.
- **Commands (one group at a time):** B1 files plus the registry test `142 passed`; `tests/unit tests/policy` `7100 passed, 140 skipped` (whole group, exit 0); `ruff check .` passes; `ruff format --check .` 1147 files already formatted; `pyright` 0 errors.

### Implementer report, Part B2 (branch `slice/h5a-memory-sources`, base `de3d8e2`)

- **Files:** `src/pa/memory/source_labels.py` (new: `SOURCE_NAMES`, `source_name`, `SourceLabel`, `label_sources`, `render_sources`, `summarise_sources`), `src/pa/cli/voice.py` (import and re-export only), `src/pa/ops/memory_view.py` (`MemoryEntry.sources`, `_label`, digest summary, export), `tests/integration/test_memory_sources.py` (new), `docs/delivery/traceability.toml` (H5a entry).
- **Pins edited on purpose (F7):** `tests/unit/test_memory_view.py` (listing literal and dropped-entry line) and `tests/integration/test_john_memory_cli.py:49` now say `from your message in Telegram, 2026-10-27`.
- **Labels:** one read per 400 events (flags, dates, existence only; no body column is selected). Owner turn = owner conversation turn under an owner-command provider id, interface from `interface_of`; otherwise `your <Provider> message` (`from_me`) or `a contact's <Provider> message`. Erased, retracted, unknown, other-owner and non-event refs all read `a source that is gone`. Date is the source's instant in Europe/Brussels.
- **Item map:** 24 `test_owner_message_dates_follow_brussels...`, `test_the_label_dates_the_source_not_the_note`, `test_terminal_and_app_turns_name_their_interface`, `test_whatsapp_labels_tell_the_owner_from_a_contact`, `test_a_source_whose_text_was_dropped_says_so`, `test_three_sources_show_two_and_one_more`; 25 `test_labels_never_read_a_body`, `test_gone_sources_all_read_the_same`; 26 `test_digest_summary_counts_chats_messages_and_newest_without_digest_text`, `test_export_lines_carry_escaped_labels`; 27 `test_pinned_notes_with_and_without_a_source` plus the three edited pins; 28 `test_no_memory_module_imports_cli`, `test_voice_re_exports_the_moved_names`, `test_the_local_event_prefix_equals_the_notes_one`.
- **Deviation:** `source_labels` holds its own `EVENT_REF_PREFIX = "event:"` (pinned equal to the notes one) because importing `pa.memory.notes` made `tests/policy/test_evaluation_closure.py` fail (voice is reachable from the evaluation).
- **Notes:** the listing still prints the empty text when there are no notes, even with digest lines (unchanged behaviour). A non-pinned note with no source keeps `saved <date>, evictable`, which cannot arise today (model notes require a source).

#### Review fixes (Part B2, second commit)

- **Out-of-range source time:** `label_sources` takes the first of `source_created_at`, `anchor.at`, `observed_at` whose year is in 1900..2200 (a local `_SANE_YEARS`, pinned equal to `pa.cli.render._SANE_YEARS`); none sane reads `date unknown` (not the gone phrase; `SourceLabel.live` now says a source exists). `text()`, the summary's newest date and the sort key are guarded and catch `OverflowError` and `ValueError`. Tests: `test_an_absurd_source_time_never_breaks_the_memory_view[9999|1]` (listing, digest summary, export), `test_a_sane_time_is_preferred_to_an_absurd_one`, `test_the_local_sane_band_equals_the_renderers`.
- **Provider names:** a provider not in `SOURCE_NAMES` reads `source` in labels (`source_name` unchanged for its other callers). `test_a_hostile_provider_string_never_reaches_a_label` (ESC, U+202E, newline).
- **Empty `()`:** the export falls back to `from sources that are gone` when a line has no labels. This is defensive: the store cannot produce a digest line without sources, so there is no test for it.
- **Channel guard:** `require_owner_channel` first in `label_sources`; `test_labels_are_refused_outside_an_owner_channel`.
- **Body guard:** `test_no_label_statement_selects_a_body_column` traces every statement on the reader connection and asserts none uses the `body` column while labels render (the existence `EXISTS` on `source_bodies` is allowed); `test_labels_never_read_a_body` stays.
- **Traceability:** B1 stated as merged at `8a8b840`; the prefix and sane-year copies are noted.
- **Commands (one group at a time):** the three named files `66 passed, 1 skipped`; `test_memory_sources.py` `23 passed`; `tests/integration -k memory` `234 passed, 1 skipped, 6314 deselected`; `tests/policy` `424 passed`; ruff check `All checks passed!`; ruff format `1163 files already formatted`; pyright `0 errors, 0 warnings, 0 informations`. The full unit group was not re-run.

### Implementer report, Part B3 (branch `slice/h5a-exclude-forget`, base `de3d8e2`)

- **Files changed:** `src/pa/ops/sources.py` (`resolve_chat`, the read-only match; `set_chat_excluded` calls it); `src/pa/web/cli.py` (`_run_chats_command` takes `read` and `interactive`; `_exclude_and_forget` replaces `_forget_chat`; `exclude --yes`); `tests/integration/test_sources_command.py` (new B3 tests; the four existing `--forget` tests now pass `--yes` and read the new report); `docs/delivery/traceability.toml` (H5a).
- **Order:** resolve (read-only) -> instance lock -> `check_report_strings` -> `preview_erase_chat` per WhatsApp connection, printed -> `_confirmed` -> on yes `set_chat_excluded`, `erase_chat_checked` per connection, `ChatNames.forget`, all under the same lock -> `render_outcome`. On no: "Nothing was changed.". With no WhatsApp connection it prints one line and still asks, then only excludes.
- **Contracts consumed:** `preview_erase_chat(confirm=)`, `erase_chat_checked(confirm=, again=)`, `check_report_strings`, `render_preview`, `render_outcome`. No change requested.
- **Item to test:** 29 order -> `test_the_preview_is_on_screen_before_the_question_and_nothing_changed_yet` (state read inside the prompt: rows, exclusion list, bridge log text); `n` -> `test_no_changes_nothing_at_all` (n, empty, no, unclear; list, log, ChatNames, database); `y` under one lock -> `test_yes_excludes_erases_forgets_the_name_and_reports_what_was_read_back` and the existing `test_forget_holds_the_instance_lock_for_the_whole_erase` (now spies on the erasure); `--yes` -> `test_the_yes_flag_skips_the_question`; `NO_TERMINAL` -> `test_no_terminal_and_no_yes_changes_nothing`; unknown reference -> `test_an_unknown_reference_is_refused_before_the_lock`; ambiguous -> `test_an_ambiguous_reference_is_refused_before_the_lock`. 30 lock held -> `test_with_the_lock_held_it_says_so_shows_no_preview_and_changes_nothing` (output is exactly the one line; list, log text, names unchanged). Also `test_exclude_without_forget_keeps_todays_flow_and_never_asks`, `test_an_erasure_that_fails_after_the_yes_says_how_to_finish`.
- **Commands:** `tests/integration/test_sources_command.py` 25 passed; `tests/integration -k "sources or forget or erase"` 364 passed, 1 skipped (symlink, Windows); `ruff check .` all passed; `ruff format --check .` 1161 files already formatted; `pyright` 0 errors; `tests/unit/test_traceability.py` 3 passed. `tests/policy` plus `test_traceability.py`: 427 passed. The full `tests/unit` group was started and stopped at about 13 percent (machine saturated); no unit test or policy test names `web.cli` or `ops.sources`, so it is not verified.
- **Limitations:** the exclusion is written just before the erasure, so an erasure that fails leaves the chat excluded (the report says to run the same command again, which still resolves an excluded chat). The tests were written after the code, not before, in this slice.

#### Review fixes (Part B3, second commit)

- **1 Every failure after the yes is reported:** the post-yes block collects `PaError`, `OSError` and `sqlite3.Error`; the exclusion step stops the erasure if it fails; each connection is tried; `ChatNames.forget` runs only when every erasure was clean, in its own guard; outcomes reached are always printed, then one "Run the same command again to finish." line, exit 1. Raw OS or database text is never echoed. Tests: `test_a_database_error_while_blanking_the_log_is_reported_and_the_rerun_finishes`, `test_a_failed_name_removal_never_hides_the_report_and_the_rerun_finishes`, `test_a_failed_erasure_leaves_the_exclusion_and_the_name_and_the_rerun_finishes` (each rerun finishes).
- **2 Not-reached lines true for this command:** `render_preview`, `render_outcome` and `check_report_strings` take `also_removed: frozenset[NotReached]` (default empty, other callers unchanged); those items leave the "Not reached" line and one "Also removed: ..." line is added. The after-report claims the logged text only when the exclusion succeeded and the name only when `ChatNames.forget` succeeded. Tests: `test_the_not_reached_line_is_true_for_this_command_and_unchanged_by_default`, `test_the_after_report_claims_only_what_the_command_removed`, `test_the_worst_case_report_fits_with_the_also_removed_line`.
- **3 Traceability:** the H5a gap text now says B1 is merged at `8a8b840`, `exclude --forget` shows a preview, and the Part C commands show none yet.
- **4 Missing tests:** `test_with_two_connections_a_failure_on_the_first_still_erases_the_second`, `test_with_no_whatsapp_connection_it_says_so_asks_and_only_excludes`, `test_an_already_excluded_chat_is_still_previewed_erased_and_reported`, and the failed-erasure test now asserts the exclusion list and the name state.
- **Commands (one group at a time):** `test_sources_command.py` 33 passed; `test_forget_preview_render.py` + `test_forget_preview.py` + `test_forget_preview_world.py` 133 passed; `tests/policy` 424 passed; `ruff check .` all passed; `ruff format --check .` 1161 files already formatted; `pyright` 0 errors. Full unit group not run, as asked. Nothing is left running.

### Implementer report, Part C (branch `slice/h5a-forget-commands`, base `cd8923b`)

- **Files changed:** `src/pa/channel/commands.py` (`ConversationReply`; both forget arms of `ConversationCommands.handle`), `src/pa/channel/conversation_text.py` (the two fixed forget sentences removed; `NO_CHAT_FORGET_TEXT` stays), `src/pa/channel/owner_router.py` (`MemoryAction.FORGET_CONFIRM` and its grammar line), `src/pa/channel/inbound.py` (sends the reply's text with its refused flag), `src/pa/cli/local_channel.py` (carries text, category and `nothing_to_do`; a memory reply's category), `src/pa/ops/memory_view.py` (two-step forget; `MemoryReply.category`), `src/pa/cli/session.py` (`_memory` with the y/N; the `/forget chat` confirm is sent as `forget_confirm`), `src/pa/cli/program.py` (`_memory_line`, a `confirm` positional and `--yes` on `memory`), `src/pa/cli/voice.py` (forget branch, failed-report branch, two help details), `docs/delivery/traceability.toml` (H5a). Tests: `test_command_parity.py`, `test_owner_router.py`, `test_cli_voice.py`, `test_telegram_memory_command.py`, `test_memory_view.py`. Six pins edited outside the named list because the old text no longer exists: `tests/integration/test_john_ask.py`, `test_ask_john.py` and `test_owner_channel_loop.py` (`Erased on` for `Done.`), `test_john_entry.py` (`Erased on`; the `n` case moved before `--yes`, since nothing is left to ask about after it), `test_john_memory_cli.py` (`memory forget ... --yes`, `Forgot 1 note`), `test_memory_recall_erasure.py` (helper reads `.text`, asserts not refused).
- **Contracts consumed:** `preview_forget_chat` and `forget_chat_checked` through `OwnerProfile` (defaults for `confirm` and `again`, which are `CONFIRM_CHAT` and `AGAIN_CHAT`), `preview_forget_note`, `forget_note_checked`, `render_preview`, `render_outcome`. No change requested to B1 to B3, `pa.core`, migrations, policy or `uv.lock`.
- **Choices to know:**
  1. `ConversationReply` also carries `nothing_to_do` (the brief names text, refused, category). The terminal needs it to skip the y/N when the preview is empty; without it `local_channel` would have to compare text.
  2. `MemoryReply` gained `category`, so a failed note confirm reaches the terminal as a `LocalResult` with the report text and its real category (INVALID_INPUT only for the view's own "Not done" refusals).
  3. Note confirm line: `Send /memory forget #<short id> confirm to do it.`; again line `... confirm again to finish.` Both are passed to the preview and the runner, so `check_report_strings` has proved they fit.
  4. The first step of a note forget does not call `_manifest_ready`, so no deletion record is opened or written; the confirm does, and refuses without it, as before.
  5. The voice names the `/forget chat` confirm `forget_confirm` and the note preview `memory_forget`; `REPORT_PREFIXES` ("Not finished (", "Could not check afterwards") is how it recognises a failed report, pinned against `render_outcome` by a test.
  6. An empty `/forget chat` answers `NO_CHAT_FORGET_TEXT` and a confirm on an empty reach still runs the checked erasure and says "Nothing was stored that this reaches, so nothing changed."
  7. The terminal's manifest line differs from Telegram's when Telegram has the record attached ("N lines listed now" against "at the next start"); this is B1's design. The note parity test skips that one line.
- **Acceptance evidence (item to test):**
  - 31 `/forget chat` in three interfaces: `test_forget_chat_preview_and_report_are_the_same_in_telegram_and_the_terminal`, `test_the_command_service_gives_telegrams_reply_or_refusal[forget]`, `test_the_session_says_the_same_as_telegram[forget]`, `test_forget_confirm_is_the_same_exact_line_in_both` (the three worlds now hold one chat message), `test_an_empty_forget_says_there_is_nothing_to_erase_and_asks_nothing`.
  - 32 F3: `test_a_forget_that_fails_half_way_reaches_the_owner_with_its_counts` (Telegram: refusal with `1 of 3 messages erased; 2 still`, not the fixed sentence; terminal: that text and category `source_unavailable`), `test_the_terminal_shows_a_half_way_failure_with_its_counts`, `test_a_failed_forget_shows_its_counts_not_the_categorys_fixed_sentence`, `test_the_report_prefixes_are_the_ones_the_renderer_writes`.
  - 33 terminal flow: `test_the_terminal_flow_shows_the_preview_asks_and_reports`, `test_the_voice_keeps_every_preview_line_and_drops_only_the_confirm_line`, `test_a_preview_of_one_line_is_not_emptied`, `test_the_verb_says_the_same_as_telegram[forget]`, `test_forget_needs_a_yes_or_no_without_a_terminal_and_takes_yes`.
  - 34 note forget: `test_the_first_step_of_a_note_forget_changes_no_row_and_shows_the_preview` (notes, history and derivations rows identical, deletion record file untouched), `test_forget_via_telegram_records_manifest` (preview, then confirm, then manifest line), `test_note_forget_is_the_same_two_steps_in_the_chat_and_the_terminal`, `test_the_memory_verb_previews_without_a_terminal_and_forgets_with_confirm_or_yes`, `test_a_forwarded_quoted_or_edited_note_forget_confirm_is_refused` (router), `test_a_forwarded_or_quoted_confirm_is_refused_and_the_note_stays` (Telegram), `test_a_forwarded_or_quoted_forget_confirm_is_refused_and_erases_nothing` (`/forget chat confirm`), `test_the_confirm_is_its_own_exact_line`, `test_a_confirm_with_anything_around_it_is_not_a_confirm`, `test_forget_unknown_id_is_refused_with_a_fixed_line` (preview and confirm).
- **Not covered:** a personal-mode note confirm with no deletion record (the memory view's `_NO_MANIFEST` path is unchanged and B1 tests `forget_note_checked`; the Telegram rig is not in personal mode); the minimal-replies setting for the forget commands (the conversation path never reads it, D8; by code reading only); the held-confirmations seam (H1b).
- **Commands (one group at a time):** changed files plus `test_john_memory_cli`, `test_memory_recall_erasure`, `test_john_ask`: `523 passed, 1 skipped`. `tests/integration -k "forget or memory_view or memory_sources or john_memory or command_parity or telegram_memory or conversation_log"`: `3 failed, 359 passed, 2 skipped` (the three were old-text pins in `test_ask_john`, `test_john_entry`, `test_owner_channel_loop`; fixed, and those three re-run with `-k forget`: all passed). A further `-k "forget or memory"` run over `test_telegram_channel`, `test_chat_edits`, `test_john_cli_session`, `test_migration_037`, `test_staged_research_origin`, `test_cli_screens`, `test_voice`: `7 passed`. `tests/unit tests/policy`: `7314 passed, 140 skipped`. `ruff check .` All checks passed; `ruff format --check .` 1163 files already formatted; `pyright` 0 errors, 0 warnings. The full integration suite and `pyright --pythonplatform Windows` were not run, as asked.

#### Review fixes (Part C, second commit)

- **Security F1, the voice never re-words a forget reply:** `/forget chat` and `/memory forget` (preview, report, refusal) go out under `FORGET_TEMPLATE = "forget_report"` (`channel/inbound.py`), which is in `VOICE_EXEMPT` (`channel/telegram.py`, granted for this change); both `deliver_held_replies` queries take `IN (owner_reply, forget_report)`, so a held report is still delivered or, when too old, cancelled and redacted. Because the template is not `owner_reply`, the minimal-replies switch does not touch it (D8). Tests: `test_the_voice_never_rewords_a_forget_preview_success_or_failure` (a hostile voice that drops "Not finished" and swaps counts is never called; preview, success and half-way failure reach Telegram as code wrote them), `test_a_held_forget_report_is_delivered_after_the_hold`.
- **Review patch 1:** `john memory <action> ... confirm|--yes` is refused with exit 2 and "only go with `john memory forget <id>`" for every action but `forget` (checked before the world opens): `test_confirm_and_yes_are_refused_for_every_memory_action_but_forget`.
- **Commands (one group at a time):** parity, telegram memory, voice, memory view and router tests `474 passed`; `tests/integration -k "voice or forget or memory_view or telegram_memory"` `201 passed, 1 skipped`; `tests/policy` `424 passed`; ruff check passed, format 1163 files already formatted, pyright 0 errors.

## Review

- Verdict: approve · changes required · blocked
- Findings (severity, file:line, failure scenario, fix):
- Verified vs assumed:

## Integration (orchestrator)

- Merged as commit:
- Checks on the integrated commit:
- Ledger updated (`docs/delivery/status.md`):

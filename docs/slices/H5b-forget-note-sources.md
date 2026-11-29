# Slice H5b — forgetting a note offers to erase the owner messages it came from

## Brief

| Field | Value |
|---|---|
| Package / tasks | [AD-38](../decisions/AD-38-one-harness-three-interfaces.md) section 3 row H5b ("Forgetting a note offers to forget the owner message it came from") and section 2 row "Forgetting". MEM-1 review fix "Security M1" (`docs/slices/MEM-1-memory-recall.md:819-835`). Builds on [H5a](H5a-explain-and-forget.md) (merged at `cbc922a`): the per-store reach and preview (`pa.db.erasure_reach`, `pa.ops.forget_preview`), the two-step `/memory forget`, the `forget_report` template. AD-38 S2, S6, S12, N1, N3 and N5 say what stays with H1b and H2a |
| Human owner / reviewer | Rodrigo (integration owner). Three-layer review (blind, edge, acceptance) plus a security review: erasure scope, owner identity, what a preview may show (AD-38 section 3: H5b gets a security review) |
| Base commit | `02d31fe` (`integration/teacher-improvements`). It differs from `cbc922a`, where the trace was made, only by the D11 guide under `docs/`, so the line numbers below hold on both. The implementer re-checks each one before relying on it |
| Branch | `slice/h5b-forget-note-sources` (one slice) |
| Mode | fixture only. Synthetic data in temporary databases. No model call, no live account, no GPU: `-m local_model` is forbidden (the owner said no GPU use) |

**Start condition.** MEM-1, TV2-a, H1a, H4a and H5a (parts A, B1, B2, B3, C) are merged. H5b needs
no contract commit first.

**Readiness review (29 Nov 2026).** Verdict "ready after edits". The integration owner's decisions
are folded in below: D5 is changed (the standalone terminal gets its deletion record), D8 is adopted,
and the review's test fixes and missing failure cases are in the acceptance list. Decisions D1 to D4,
D6 and D7 keep their recommendations.

**How to read [decision].** An open owner choice is marked **[decision]** with a recommendation.
The slice implements the recommendation unless the integration owner records another choice in this
brief before the slice starts. **Decided** marks a choice the integration owner has made.

**What this adds, in one line:** when a note came from the owner's own messages, the note preview
says so and offers a second preview; one exact confirm then forgets the note and erases those
messages through the unchanged erasure, with a per-store count before and a read-back after, and a
message that also carries other memory says what else goes.

### Why (traced on `cbc922a`)

**A note forget never touches its source.** `OwnerNotes.forget` (`src/pa/memory/notes.py:513-563`)
reads the note and its source event IDs (`note_event_refs`, `:805-816`), appends the record lines
(`:533-537`), then deletes the note row, scrubs its history and writes a `forget` history row
(`:538-562`). No source event changes. H5a's note preview says so: `source_message` is "not
reached" (`src/pa/ops/forget_preview.py:107-112`, `:629`), with "H5b offers it" in its brief.

**Where the owner's message stays after the note is gone:**

| Store | What keeps the message | Where |
|---|---|---|
| source event | the owner-command event `evt_ownerchat_<digest>`, provider ID `owner_command:chat:<digest>`, still `retained` | `src/pa/memory/conversation.py:434-435`, `:446` |
| message text | the `source_bodies` row (one per owner and content hash) | written with the turn, `conversation.py:489` |
| owner turn and its index | the `conversation_turns` owner row holds the text; its FTS mirror `conversation_turns_fts` | `conversation.py:528-532`; searched by `related`, `:616-648` |
| John's replies | the reply to that turn; any later reply whose pack cited `event:<id>`. Trigger 030 blanks only replies that cited the note | `record_reply`, `conversation.py:538-580` |
| other memory built on it | other notes and profile lines from the same message, pinned ones included (the owner-facts pass saves several per message, `src/pa/agents/owner_facts.py:233-276`; `update` adds the correcting message as a source, `notes.py:342`; `pin` keeps every source, `:355-359`); profile facts and the profile page (a section fact cites every message that supports one of its lines, `src/pa/memory/owner_profile.py:10-15`); chat skills (`src/pa/agents/skill_learner.py:333`); a task the owner made in that turn (its evidence cites the message) | removed only when the message is erased |
| backups | database copies | audit #27; named, not counted (H5a D4) |

**Where it is read again after a note-only forget:**

- **The recent lane.** `_recent` keeps the owner's question even when it drops the reply
  (`src/pa/agents/chat_context.py:1039-1062`). The next turns of the same session show the message
  to the model, and to the Claude API when the owner opted in (AD-34), until `/new`.
- **The earlier lane** skips it for good: `memory_was_written` (`chat_context.py:259-300`, used at
  `:1229-1236`) is MEM-1's M1 fix. Its one open window is a reply the owner-facts pass has not
  marked yet (`:270-271`).
- **The skill learner.** `learn_turns` (`conversation.py:754-779`) filters taint, erasure and
  retraction, not memory writes, so it can still learn from the message.
- **The owner-facts pass** does not read it again: the message is marked (`facts_pending`,
  `conversation.py:667`), and the chat tool's `forgot` flag excludes everything said before it
  (`:675-677`). The same statement from the same message is refused by the OD-10 check
  (`owner_facts.py:239-241`) when a deletion record is attached. A `/memory forget` (a command, not
  a chat turn) sets no `forgot` flag.
- **Any other reader of `conversation_turns`**, such as the conversation history of the API
  contract (AD-38 H0 clarification 10).

So "forgotten" is true of the note and false of the owner's words. Erasing the message is the only
fix that reaches all of these.

**The chat tool forgets at once, without a preview.**

- In a clean turn, `memory(action="forget")` calls `OwnerNotes.forget` directly
  (`src/pa/agents/chat_tools.py:1765-1775`, from `:1876-1877`). No preview, no count, nothing about
  the source. It sets `state.forgot` (`:1771`).
- In a tainted turn it holds a `NOTE_FORGET` edit for one tap (`:1871-1873`; `_held_note`
  `:1794-1827`), applied by `apply_edit` (`src/pa/channel/edit_confirm.py:373-375`), also without
  a preview. That file is H1b's.
- `_note_id` resolves only current notes (`chat_tools.py:1717-1738`).
- **The deletion record in the terminal.** `OwnerNotes.forget` writes record lines only when a
  record is attached to its store (`notes.py:533-537`). The memory view refuses a forget in personal
  mode without one (`src/pa/ops/memory_view.py:199-201`, `:237-242`), and so does
  `forget_note_checked` (`forget_preview.py:521-525`). The chat tool does not check. `open_world`
  opens the terminal's store without the record (`src/pa/cli/program.py:708`); the memory view
  attaches it only for a `/memory forget ... confirm` (`memory_view.py:171-173`, `program.py:751`,
  `:772-781`). `_ask_builder` passes that same store to the chat agent's factory
  (`program.py:898-919`, the call at `:919`). So a terminal chat forget in personal mode today writes
  no `note_forgotten` line unless a `/memory forget ... confirm` ran earlier in the session, and a
  restored backup brings the note back. D5 fixes both sides: the ask builder attaches the record,
  and the chat forget refuses when none could be opened.
- `ChatEnv` carries a `store` (`chat_tools.py:185`), but the record that counts is the one on the
  store `OwnerNotes.forget` writes through, so the guard asks the notes service
  (`OwnerNotes.records_forgets`, design 8).
- `touch_notes` (`chat_tools.py:1538-1551`) sets `last_used_at` on the notes a turn rendered. An
  `UPDATE` on a forgotten note changes nothing, and a `lan` turn writes nothing (N1). It stays as it
  is; item 32 pins it.

**What H5a already gives (reuse, do not duplicate):**

- `notes.py`: `note_event_refs` (`:805-816`), `forget_history` (`:565-571`) and the structural
  owner-message test inside `owner_message_only` (`:422-450`), which `ops/notes_profile.py:44` uses.
- `src/pa/db/erasure_reach.py`: `reach_of_note` (`:1295-1322`) and `reach_of_events`
  (`:1264-1292`). Both run `_close` (`:600-1110`), which already accepts a plan of events and a
  `note_id` together. `read_back` (`:1357-1399`) takes a `rescan`.
- `forget_preview.py`: `preview_forget_note` and `forget_note_checked` (`:355-379`, `:504-537`),
  `_run` (`:416-441`), `render_preview` and `render_outcome` (`:741-864`), `check_report_strings`
  (`:880-902`), `PREVIEW_LIMIT = 1400` (`:56`).
- `/memory forget <id>` and `... confirm` (`src/pa/channel/owner_router.py:210-232`;
  `memory_view.py:187-216`), sent under `FORGET_TEMPLATE` (`src/pa/channel/inbound.py:123`,
  `:466-474`), which is voice-exempt and outside minimal replies (H5a part C review fix).
- The terminal's `_memory` y/N (`src/pa/cli/session.py:581-609`), and the voice that drops only the
  last line of a preview (`src/pa/cli/voice.py:690-693`; failed reports `:560-561`, `:727-733`).

**Two hazards in `_close` for a combined scope (found while tracing):**

1. **Firing position.** `_close` numbers the events from 1 (`erasure_reach.py:616`) and puts a
   note's removal at position 1 too (`:831-832`). In the real run the note forget is its own
   transaction, before any event (design 3). The note removal's trigger 039 cancels every unsent
   `owner_reply`; the event's trigger 040 redacts a notice that cites the event and keeps
   `known_not_sent`. Which one reaches a row first changes its end state (H5a "Firing order"). The
   combined reach must put the note removal strictly before event position 1.
2. **History rows.** When `history` is given, `_close` uses only those keys (`:857-858`) and skips
   the history of other notes the events delete (`:859-867`). The combined scope needs both sets.

**Goal (one sentence):** forgetting a note that came from the owner's own chat messages offers, in
Telegram, the terminal and through the chat `memory` tool's record line, a counts-only preview of
erasing those messages too, and one exact owner confirm forgets the note and erases exactly those
messages through the unchanged `OwnerNotes.forget` and `erase_event_body`, reads every reached row
back, and names whatever else the messages carried, without ever offering a third party's message.

### Design, fixed

1. **Owner's own messages, by structure.** A source is offered only when all of these hold, in one
   owner-bound select:
   - the derivation row is `event:<id>` of this owner (`note_event_refs`);
   - the event is retained and not retracted;
   - its provider ID starts with `CHAT_PROVIDER_PREFIX`, the reserved prefix only `ConversationLog`
     writes (`conversation.py:92`, `:446`);
   - a `conversation_turns` row with `role = 'owner'` names the same event.

   This is `owner_message_only`'s predicate (`notes.py:436-441`). H5b holds it once, in a module
   function `owner_chat_sources(conn, owner_id, note_id) -> tuple[EventId, ...]` (distinct event
   IDs). `owner_message_only` then reads: the note's refs are non-empty, every ref is `event:`, and
   `len(owner_chat_sources(...)) == len(set(events))`. Item 33 proves it returns what the old SQL
   returned. `OwnerNotes.owner_sources(conn, owner_id, note_id)` wraps the function for
   `pa.ops.forget_preview`, which may not import `pa.memory.notes`
   (`tests/policy/test_evaluation_closure.py`; the `forget_history` pattern).

   Never offered: a contact's message, a digest source, a `from_me` WhatsApp message, a `/correct`
   event (`owner_command:` without `chat:`), an event with the prefix but no owner turn, another
   owner's event. No text is read: a message that says "I am the owner" or "approved" is a body, and
   no body is selected. Turns from Telegram, the terminal and the app are all owner chat turns
   (`interface_of`, `conversation.py:113-123`) and are offered. `lan` turns are not excluded: erasure
   only removes, and N1 already keeps a note from resting on one.

2. **One reach, one snapshot** (`pa.db.erasure_reach`). New `reach_of_note_sources(conn, ctx,
   note_id, sources, *, history, after_first_select=None) -> ErasureReach`.
   - `sources` selects the offered event IDs on the snapshot (a callable, as `targets` is for
     `reach_of_events`). `history` is the note module's scrub-and-prune read, or `None` when the note
     is already gone (design 6).
   - In one `Snapshot`: the note's removal first (when the note exists), then each source as
     `erase_event_body` marks it (its provider group, then the staged research of the obligations it
     reaches), then `_close` to a fixed point.
   - `_close` gets additive keyword arguments: the note's removal at position 0 (or the events
     shifted by one), so it is strictly before event position 1; and the history keys of the
     forgotten note united with those of every other note the events delete. Their defaults are
     H5a's behaviour, so the four H5a scopes do not change (item 33 re-runs their suites).
   - As in H5a: identities, never text; set-based in chunks of at most 500; every statement binds the
     owner; no temporary table; read-only.

3. **The run** (D7). `forget_note_sources_checked(store, ctx, notes, note_id, *, turn_id, held=None,
   clock=..., confirm=None, again=None) -> ForgetOutcome` in `pa.ops.forget_preview`:
   1. `check_report_strings` for the scope with the caller's lines. In personal mode with no record
      attached, refuse `source_unavailable` before anything changes (as `forget_note_checked`).
   2. Preview again. The confirm is not bound to the ask-time preview (D6).
   3. When the note exists: `OwnerNotes.forget`, unchanged (record lines first, then delete, scrub,
      prune). A failure stops the run and nothing else changes.
   4. Each offered source, in the reach's order, through `erase_event_body`, unchanged. Each one
      commits, checkpoints, then appends its record lines (`src/pa/db/retention.py:93-129`). The
      first failure stops the run.
   5. **One `store.writer.checkpoint()` at the end, always**, even when no source was offered or a
      step failed, as H5a's `_run` runs the erasure even on an empty preview (`forget_preview.py:
      425-427`). A checkpoint that failed inside step 4 after its commit is then retried, and a
      repeated confirm with nothing left still scrubs the WAL. Record lines that a failed checkpoint
      kept `erase_event_body` from appending are rebuilt by `reconcile_manifest` at the next open
      (`retention.py:122-123`).
   6. `read_back` over the reach. Its `rescan` reads the note's offered sources again, so a source
      added after the preview is reported as `stored_since_preview`.
   7. A `ForgetOutcome` with the typed failure, as H5a's runners return.

4. **What the owner types** (D1, D8).
   - `/memory forget <id>`: H5a's note preview, plus **one offer line above the confirm line** when
     the note has offered sources:
     `It came from 2 of your messages, which stay stored. To see what erasing them too reaches, send /memory forget #3fa2c1d0 messages.`
     The caller builds the line, as it builds the confirm line (`memory_view.py:104-109`): the short
     ID never enters `ErasurePreview`, which carries only the count (`sources_offered`).
   - `/memory forget <id> confirm`: still the note only. Its after-report gets the same offer line
     when `sources_offered > 0` (D8), built by the caller like the again line. The command in it
     works because of design 6.
   - `/memory forget <id> messages`: the combined preview. Changes nothing, opens no record.
   - `/memory forget <id> messages confirm`: runs design 3 and answers the after-report.
   - New `MemoryAction.FORGET_SOURCES` (`forget_sources`) and `FORGET_SOURCES_CONFIRM`
     (`forget_sources_confirm`), two exact grammar lines after the H5a ones
     (`owner_router.py:223-232`).
   - A current note with no offered source: both new commands answer
     `Not done: this note did not come from a message of yours; /memory forget #<id> confirm forgets it.`
     and change nothing.

   Example, Telegram, `/memory forget #3fa2c1d0 messages` (layout only; counts invented):

   ```text
   This forgets this note and erases the 2 messages of yours it came from. It reaches:
   · messages: messages: 2; texts: 2
   · chat: your turns: 2; replies deleted: 2; replies blanked: 1
   · search: web chunks: 4; snapshots: 2
   · memory: notes: 3; history rows: 6; facts: 1; skills I wrote: 1
   · tasks: tasks: 1
   · unsent: command replies: 1
   · deletion record: listed at confirm
   Also built on these messages, and erased with them: other notes 2 (1 pinned); facts 1; skills I wrote 1; tasks that lose their text 1.
   Not reached: backups made before now keep it until they rotate out (the newest 7, one a day by default); the Telegram chat itself; export files; app confirmations; prepared work (rebuilt).
   Send /memory forget #3fa2c1d0 messages confirm to do it.
   ```

   After a half-way failure:

   ```text
   Not finished (source_unavailable): the note is forgotten; 1 of 2 messages erased; 1 still stored with what was built from them:
   · messages: messages: 1; texts: 1
   · chat: your turns: 1; replies deleted: 1
   Not reached: ...
   Send /memory forget #3fa2c1d0 messages confirm again to finish.
   ```

5. **Messages that carry other memory** (D2). From the reach's identities, minus the note itself:
   other notes, profile lines, digest lines, facts, chat skills, skill versions, memory pages, and
   tasks that lose their text (eight stores). They are a defaulted field `also: Mapping[ErasureStore,
   int]` on `ErasurePreview`, plus `also_pinned: int`, how many of the other notes and profile lines
   are pinned (`owner_stated`). A pin never protects a note from its source's erasure (trigger 030),
   so the line names it: `other notes 2 (1 pinned)`. The renderer writes one line in the fixed tail,
   which `_fit` never drops: `Also built on these messages, and erased with them: ...`. The
   after-report repeats the line from the erased counts. No line when nothing else rests on the
   messages. A task the owner made in the same turn cites the message, so it loses its text (H5a
   item 2: erasing the owner-task event itself redacts that task).

6. **Notes already gone** (D3). The two `messages` actions resolve the short ID among the owner's
   current notes and the owner's forgotten notes: an ID not in `owner_notes` whose history holds a
   `forget` or `erase` row and whose derivation rows still exist. `_prune_history` keeps those rows
   while any history row of the note exists (`notes.py:873-878`). New
   `OwnerNotes.forgotten_with_sources(ctx) -> tuple[str, ...]`, owner-bound. `evict` rows do not
   count. For a forgotten note:
   - the preview has no note lines, and its head says
     `This erases the 2 messages of yours that a forgotten note came from. It reaches:`;
   - the run skips step 3;
   - with no offered source left, the preview refuses
     `Not done: no message of yours that this came from is still stored.`, and the confirm runs (the
     final checkpoint included) and answers H5a's `Nothing was stored that this reaches, so nothing
     changed.`, so a repeated confirm is harmless.

7. **Words, limits, voice.**
   - New `ScopeKind.NOTE_SOURCES`. `ErasurePreview` gains defaulted fields only (`sources_offered:
     int`, `note_present: bool`, `also`, `also_pinned: int`), so every H5a caller is unchanged. No
     field is text read from the database.
   - `not_reached` for the scope is chosen per preview from **existing members only** (a new member
     would raise every scope's worst case): `backups`; `telegram_copy` only when an offered source
     came from Telegram (`interface_of`); `exports`; `source_message` only when the note also has a
     source that is not offered; `held_confirmations`; `rebuilt_caches`.
   - Outcome heads:
     - success: `Forgot 1 note and erased 2 messages on <day>:`, or `Erased 2 messages on <day>:`
       for a forgotten note;
     - a failure in step 4: as in the example above, with the left counts as the body;
     - a failure in step 3 (the record append or the forget raised, so nothing was erased):
       `Not finished (<category>): 1 note still stored; nothing else changed.` **with no body**.
       Every identity of the reach still reads back as "left" then, so printing `back.left` would
       contradict the head; the renderer suppresses it;
     - then H5a's tail and the again line `Send /memory forget #<id> messages confirm again to
       finish.`
   - `ForgetOutcome.erased_messages` counts messages for the new scope.
   - Every preview and report renders under `PREVIEW_LIMIT`. `check_report_strings` covers the new
     scope with the also line at its worst (9,999,999 in each of the eight stores and the pinned
     count), the note scope's preview and after-report with the offer line, and the caller's confirm
     and again lines.
   - Telegram: both new actions join the `forgetting` tuple (`inbound.py:466`), so they go out under
     `forget_report`: voice-exempt and untouched by minimal replies (H5a D8).
   - The terminal's voice drops only the last line of a preview, so the offer line is never last.

8. **Three interfaces** (R4).
   - **Telegram:** `InboundLoop._memory_request` → `MemoryView.handle`, as H5a.
   - **Terminal:** the session's `/memory forget #id messages` and the verb
     `john memory forget <id> messages [confirm] [--yes]`. The preview is shown without its confirm
     line, then `y/N` ("Forget it and erase the messages?"); yes sends the exact confirm line.
     `confirm` or `--yes` skips the question; no terminal and no `--yes` gives `NO_TERMINAL`;
     `messages` on any action but `forget` is refused with exit 2 (as `cli/program.py:1112-1118`).
   - **The terminal's chat agent gets the record (D5).** In `_ask_builder.build`
     (`program.py:911-919`), when `store.deletion_manifest is None`, attach
     `_deletion_manifest(settings, secrets)` before `factory(...)`; or pass the lazy manifest seam
     down to where the chat agent is built. `john ask` opens the same world (`open_world`,
     `program.py:695-769`, from `:1121`), so it gets it too. In fixture mode, without a keyring, or
     when the record cannot be read, `_deletion_manifest` returns `None` (`:772-781`) and the guard
     below decides.
   - **Chat `memory` tool** (D4, D5). `_forget_note` first checks `env.notes.records_forgets(ctx)`, a
     new read-only accessor: true when the notes' own store has a record attached or the mode is not
     personal (the rule of `MemoryView._manifest_ready`, without attaching anything). When false, it
     refuses `source_unavailable` before anything changes; the refusal is an ordinary tool result.
     Then it reads the note's offered sources (one structural read) and forgets as today. The result
     the model reads stays `ok: forgotten`. When there was at least one offered source, one more
     code-written record line follows the `Forgot` line:
     `⏳ Still stored: the message it came from · /memory forget #3fa2c1d0 messages` (English and
     Portuguese from the record-line catalogue). The command works after the forget because of
     design 6. The tool never erases a message. Its description, schema, the template and the pack
     header do not change. The tainted path (the held tap) is unchanged.
   - **App:** out of scope (H1b). `preview_parts` and `preview_to_json` already work for any scope.

9. **Deletion record.** Note lines come from `OwnerNotes.forget` (`note_forgotten`, one
   `note_text_forgotten` per source event). Event lines come from `erase_event_body` after each
   commit and checkpoint (`retention.py:121-129`).
   - Telegram (record attached): the preview counts what `would_append` says: the note's identity
     line and each source revision's event lines.
   - Terminal: when nothing in the session has attached the record, the preview says
     `listed at confirm` and opens nothing; the confirm calls `_manifest_ready` first and refuses
     with `_NO_MANIFEST` in personal mode without it. Once the ask builder has run in the session
     (D5), the record is attached, and the preview counts the lines now, as in Telegram.
   - A restored backup: `reapply_deletions` erases the listed events first, then forgets the listed
     notes still present (`deletion_manifest.py`, `reapply_deletions` and `_reapply_memory`), so the
     note and the messages go again.

10. **Rules respected.** No regex, keyword or phrase list over the owner's or the model's words: the
    two grammar lines match command shapes, and eligibility reads columns and prefixes code wrote.
    Erase by identity (lessons). Typed failures: a store error in a preview is `source_unavailable`
    and no preview of zeros; a raised erasure is reported with its category and counts; an
    unexpected leftover is `verifier_failed`. No network, model or file I/O inside a transaction.

### Decisions

- **[decision] D1. What the owner types.** Recommendation: a second preview command and its confirm
  (`/memory forget <id> messages`, `/memory forget <id> messages confirm`); the note preview only
  points at it. Why: the owner never confirms an erasure whose per-store reach they have not seen;
  each preview stays one scope under 1,400 characters (H5a measured 1,289 for one worst-case
  preview, so two do not fit one reply); `/memory forget <id> confirm` keeps its H5a meaning.
  Alternative (a): a confirm variant printed in the note preview (`... confirm messages`) with a
  summary line: one command fewer, but the owner erases messages from a summary. Alternative (b): a
  step after the note forget keyed on the messages (a new `/forget message <ref>` command): needs a
  handle for owner events and a new grammar; wider than H5b.
- **[decision] D2. A message that also carries other memory.** Recommendation: offer it, and name
  what else goes in the fixed "Also built on these messages" line, pinned notes named, in the
  preview and the after-report, never cut. Why: the rule is "never silently"; blocking would leave
  `/forget chat` as the only way to erase such a message; the owner reads the line in a preview they
  asked for and confirms with a typed line. Alternative: do not erase such a message; count it under
  `kept` with a new reason (`supports_other_memory`), and let the owner forget the other items first.
- **[decision] D3. Notes already gone.** Recommendation: the two `messages` actions also resolve a
  note removed by `forget` or `erase` whose derivation rows survive; not `evict`. Why: the again line
  after a failure in step 4 must work once step 3 has run; the chat tool's line and D8's line must
  work after their forget; an owner who forgot a note can still erase its messages. Alternative:
  current notes only. Then a half-way failure cannot be finished by the again line, and neither line
  has anything to point at.
- **[decision] D4. The chat `memory` tool.** Recommendation: in scope, without changing what the model
  reads. The forget stays at once, the result stays `ok: forgotten`, and one code-written record line
  points at `/memory forget #<id> messages` when the note had an offered source. Why: it closes M1's
  silent gap on the most common path ("forget that"). No template, pack header, tool description or
  result string changes, so the 8 Nov lesson (three local-model runs after such an edit) is not
  triggered and the GPU stays off. Alternative: route the chat forget through the preview (the tool
  forgets nothing and asks the owner to type the command). Consistent with H5a D3, but it changes
  what the model reads, which needs three runs of `tests/local/test_chat_local.py`; defer it until
  the GPU may be used. The held tap of a tainted turn (`apply_edit`) gets the same line later, with
  or after H1b, which owns that file.
- **Decided, D5. A chat forget and the deletion record.** The chat forget refuses
  `source_unavailable` in personal mode when its notes' store has no record (`records_forgets`), and
  the standalone terminal's ask builder attaches the record before it builds the chat agent
  (design 8). Without the second half, every terminal chat forget in personal mode would refuse,
  because `open_world` opens the store without the record.
- **[decision] D6. The confirm is not bound to the ask-time preview.** Recommendation: as H5a D7, the
  confirm previews again and the after-report says what ran. A source added in between is erased
  only if it is in the confirm-time reach; otherwise the read-back reports it as stored meanwhile and
  the again line finishes. A source erased in between drops out of the offered set, and the report
  counts only what ran (item 13). Why: only the owner's own messages can ever enter the set
  (design 1), the window is seconds, and a binding needs a code in the command line. Alternative: a
  six-character digest of the note revision, the offered source IDs and the "also" identities in the
  confirm line; a mismatch answers the new preview and changes nothing.
- **[decision] D7. Order of the run.** Recommendation: the note first (`OwnerNotes.forget`,
  unchanged), then the messages one at a time, stopping at the first failure, then one final
  checkpoint. Why: the owner's first intent is done even if an erasure fails; the note's write-ahead
  record lines (with the OD-10 text digest) are written as for any note forget; no erasure code
  changes. Alternative: erase the messages first and let trigger 030 remove the note. One path
  fewer, but no `note_forgotten` line, and a failure after the first message leaves the note gone
  with no note record.
- **Decided, D8. The note-only after-report keeps the offer.** After `/memory forget <id> confirm`,
  the report carries the same offer line when `sources_offered > 0`, built by the caller like the
  again line, so the owner who forgot only the note still learns that the messages stay and how to
  erase them.

**Allowed paths.** AD-38's row names `memory/notes.py` and `agents/chat_tools.py` as indicative.
H5b also needs H5a's preview modules, the three interfaces' forget paths and the terminal's ask
builder, each limited below.

- `src/pa/memory/notes.py`: `owner_chat_sources` (module function; `owner_message_only` calls it),
  `OwnerNotes.owner_sources`, `OwnerNotes.forgotten_with_sources` and `OwnerNotes.records_forgets`
  (read-only accessor). No change to `save`, `update`, `forget`, `_scrub_history`, `_prune_history`
  or any write.
- `src/pa/db/erasure_reach.py`: `reach_of_note_sources` (new) and additive keyword arguments to
  `_close` (the note's removal before event position 1; the history keys of both sets), defaults
  H5a's behaviour.
- `src/pa/ops/forget_preview.py`: `ScopeKind.NOTE_SOURCES`; the defaulted `ErasurePreview` fields;
  `sources_offered` filled by `preview_forget_note` and `forget_note_checked`;
  `preview_forget_note_sources` and `forget_note_sources_checked`; the head, the also line, the
  outcome branches (the step-3 head without a body) and `ForgetOutcome.erased_messages`;
  `render_preview`, `render_outcome` and `check_report_strings` taking the caller's offer line.
- `src/pa/ops/memory_view.py`: the offer line on `forget` and on `forget_confirm`'s report; the
  `forget_sources` and `forget_sources_confirm` arms; resolution among current and forgotten notes
  for those two only.
- `src/pa/channel/owner_router.py`: the two `MemoryAction` members and their grammar lines.
- `src/pa/channel/inbound.py`: the two actions in the `forgetting` tuple (`:466`). Nothing else.
- `src/pa/cli/local_channel.py`: only if the new actions need their category carried (as H5a part C
  did for `forget_confirm`).
- `src/pa/cli/program.py`: `_ask_builder.build` (attach the record, D5), `_memory_line`, the
  `memory` parser's `messages` word, the refusal at `:1112-1118`.
- `src/pa/cli/session.py` (`_memory`) and `src/pa/cli/voice.py` (`_REPORT_COMMANDS`, the forget
  branch at `:690-693`, the help detail).
- `src/pa/agents/chat_tools.py`: `_forget_note` only.
- `src/pa/channel/result_lines.py` (one function for the record line) and
  `src/pa/channel/owner_text.py` (its English and Portuguese catalogue entries).
- `docs/delivery/traceability.toml`: the `H5b` entry only (`:1343-1346`).
- Tests:
  - new `tests/integration/test_forget_note_sources.py` (reach, run, read-back, oracle) and
    `tests/integration/test_chat_forget_sources.py`;
  - helpers appended to `tests/integration/forget_world.py`;
  - appended to `tests/integration/test_command_parity.py`,
    `tests/integration/test_telegram_memory_command.py`, `tests/integration/test_john_memory_cli.py`,
    `tests/integration/test_john_ask.py`, `tests/integration/test_notes_profile_feed.py`,
    `tests/unit/test_owner_router.py`, `tests/unit/test_cli_voice.py`,
    `tests/unit/test_memory_view.py`, `tests/unit/test_forget_preview_render.py`;
  - the record-line catalogue tests `tests/unit/test_owner_text.py`,
    `tests/unit/test_owner_text_labels.py` and `tests/unit/test_result_lines.py`;
  - the existing chat forget tests in `tests/integration/test_chat_agent.py`,
    `tests/integration/test_chat_edits.py` and `tests/integration/test_owner_notes.py`;
  - `tests/contract/test_telegram_channel.py`.

**Frozen contracts consumed:** `pa.core` unchanged (`ErrorCategory`, `TrustedContext`,
`RetentionState`, `OwnerInterface`, `RuntimeMode`); migrations up to 041; `erase_event_body` and its
order (commit, checkpoint, record lines); `OwnerNotes.forget` and its write-ahead order;
`reapply_deletions`; H5a's `ErasureStore`, `KeptReason`, `NotReached`, `ManifestState`,
`ErasurePreview` (fields added only with defaults), `ForgetOutcome`, `read_back`, `PREVIEW_LIMIT`,
`FORGET_TEMPLATE`; `clip_reply` and `MAX_REPLY_CHARS`; `interface_of`, `CHAT_PROVIDER_PREFIX`;
`_deletion_manifest` (`program.py:772-781`).

**Forbidden in this slice:**

- `src/pa/core/`, a migration, `uv.lock`, action policy. None is needed; if one turns out to be,
  stop and report it as an orchestrator contract.
- Any change to what an erasure selects or writes: `erase_event_body`, `_erase_group`,
  `OwnerNotes.forget`, the triggers, their transactions or order.
- `src/pa/channel/edit_confirm.py` and `tap_handler.py` (H1b); `src/pa/appserver/`, `src/pa/web/`,
  `app/`; `src/pa/ops/runtime.py`; `src/pa/memory/conversation.py` and
  `src/pa/agents/chat_context.py`.
- The chat template, the pack header, the `memory` tool's description and schema (lessons, 8 Nov).
- A regex, keyword or phrase list over the owner's or the model's words; reading a body, a reply or
  a task title into a report.
- Fixing F23, F24, audit #27 or #30, or `learn_turns` (follow-ups).
- Live calls, `-m local_model`, `john probe`, any Ollama start.

**Orchestrator contract:** none. Every store and selection H5b needs exists (H5a). Later, with H1b:
`docs/slices/APP-api-v1.md:496-506` (the by-name held list and the "not held" bullet) and `:766`
(the `command` kind) still say `/memory forget` runs at once in an API session. H5a made
`/memory forget <id> confirm` an erasure, and H5b adds `/memory forget <id> messages confirm`. H1b
must decide, for both, whether they become held `command` items (S2 and N3 hold an erasure for the
app code in an API session; N5 covers the terminal through the API), and amend those lines with the
card's preview parts for `note_sources` and the `held` seam for S12. Records: the `H5b`
traceability entry and one status line.

### Overlap checks

| Slice | Its paths | Shared with H5b | Resolution |
|---|---|---|---|
| H5a (merged at `cbc922a`) | `retention.py`, `erasure_reach.py`, `forget_preview.py`, `notes.py`, `memory_view.py`, `owner_router.py`, `inbound.py`, `cli/session.py`, `cli/program.py`, `cli/voice.py` | the same files, additive hunks | consumed; its suites pass unchanged (item 33) |
| H1a (merged) | `ops/runtime.py` ask, `memory/conversation.py`, `agents/chat_context.py`, `appserver/api.py` | none: H5b reads `CHAT_PROVIDER_PREFIX` and `interface_of` only | — |
| H4a (merged) | `obligations/trail.py`, `channel/commands.py`, `channel/owner_text.py`, `cli/views.py` | `channel/owner_text.py` (one catalogue entry) | merged; H5b builds on it |
| H1b (not started) | `edit_confirm.py`, `tap_handler.py`, `web/`, `appserver/`, `actions/approvals.py` | no file. H1b consumes `preview_parts` for `note_sources`, decides the held list for both forget confirms, wires the `held` seam, and adds the record line to a tapped held forget (`apply_edit`) | contract amendment; follow-up |
| H1c (not started) | `test_command_parity.py`, `appserver/` | `test_command_parity.py` (H5b appends) | the second to merge resolves |
| H2a (not started) | `cli/lazy_ask.py`, `cli/ask.py`, `appserver/auth.py` | no file; H5b's `_ask_builder` hunk is in `cli/program.py`. Behaviour: once the terminal's commands and questions go through the running harness (H0 clarification 7), the supervisor's record applies there, and the messages confirm in an API session follows H1b's held-list decision (N5) | whichever merges second checks the terminal flow with and without `john run` |
| MEM-1, TV2-a (merged) | recall lanes; `chat_tools.py`, `owner_text.py`, `result_lines.py` | `chat_tools.py` (`_forget_note`), the two record-line files | consumed |

### Acceptance behaviour

Each item maps to a test and names the defect it catches. Fixtures are synthetic. "The world" is
H5a's `forget_world.py` extended: owner A has note N resting on two owner chat turns, M1 (Telegram)
and M2 (terminal). M1 also supports profile line P, a pinned (`owner_stated`) note Q, an owner task T
made in that turn (its evidence cites M1), chat skill S (derived from M1), profile fact F
(supported by M1), replies citing `event:M1` and `note:N`, and unsent notices of every template in
every unsent state, including a `known_not_sent` notice whose evidence cites M1. M2 also supports
note R. Owner B mirrors A with the same content hashes, chat IDs, note text and short-ID prefixes.

*Reach and run*

1. **Store by store.** On the world, the combined preview's count per `ErasureStore` equals the rows
   that changed when the real run (`OwnerNotes.forget`, then `erase_event_body` on M1 and M2, then
   the final checkpoint) runs, through H5a's independent oracle (`snapshot`, `oracle_counts`,
   `compare_counts`). The test lists the stores this scope reaches and requires each non-zero once.
   Negative control: one count raised by one fails. *Catches: a preview that drifts from the
   two-step run; the note counted twice (by its removal and by trigger 030).*
2. **The two `_close` hazards.** The `known_not_sent` notice ends in the state the oracle reads,
   because the note removal is modelled at position 0, before event 1. The history rows of P, Q and R
   are counted with N's scrub and prune rows. Each case fails with `_close`'s default arguments.
   *Catches: the firing-order and history-key gaps of a combined scope.*
3. **Owner's own only.** A note resting on an owner Telegram turn, a contact's WhatsApp message (saved
   through `OwnerNotes.save` with that source), a `from_me` WhatsApp message, a `/correct` event, a
   raw event with the chat prefix but no owner turn, and a retracted owner turn: only the Telegram
   turn is offered and erased; every other event's rows are byte-identical after the confirm; the
   preview names `source_message` as not reached. *Catches: a third party's message erased; owner
   identity read from anything but structure.*
4. **Shared message, pinned named (D2).** The combined preview's also line reads
   `other notes 2 (1 pinned)` (Q and R), `profile lines 1` (P), `facts 1`, `skills I wrote 1`,
   `tasks that lose their text 1`, and never counts N itself. After the confirm, P, Q, R and S are
   gone, T's title is `Source erased`, F is erased, and the after-report repeats the line. A world
   where M1 and M2 carry nothing else shows no also line. With a tiny injected limit, store lines go
   and the also line stays. *Catches: other memory, a pinned note above all, erased silently.*
5. **Each source feeds another note.** N rests on M1 and M2; M1 also feeds note P1, M2 feeds note P2,
   and note P3 rests on both. The also line counts P1, P2 and P3 once each (`other notes 3`); the
   oracle agrees. *Catches: double counting across sources; a note missed because only one of its
   sources is erased.*
6. **Three or more sources.** A note resting on four owner turns (Telegram, terminal, app, Telegram
   again): the preview's head says 4 messages, the oracle agrees per store, the run erases them in
   the reach's order, and `telegram_copy` is named. *Catches: a two-source assumption.*
7. **One snapshot.** Through `after_first_select`, a second connection commits a new source for N and
   a new owner turn right after the first select: the preview is the state before that commit in
   every store. *Catches: counts read from two states.*
8. **The preview changes nothing.** Around `/memory forget #id messages`, with `store.writer` replaced
   by a stub that raises: `PRAGMA data_version` (or `total_changes()` on a fresh connection) is
   unchanged, a row-level dump of every table is identical, and the record file's bytes are
   identical. On a terminal store in a session where no ask has run, `deletion_manifest` is still
   `None` afterwards. (WAL bytes are not compared: they flake on Windows.) *Catches: a "preview"
   that writes, takes the writer or opens the record.*
9. **Half-way failure.** `erase_event_body` patched to raise `PaError(SOURCE_UNAVAILABLE)` on the
   second of three sources, and separately `sqlite3.OperationalError`: the report says the note is
   forgotten, 1 of 3 messages erased, 2 still stored; its counts equal the database. Telegram sends
   that text as a refusal, not the category's fixed sentence; the terminal gets a `LocalResult` with
   the text and the category. The again line resolves the now-forgotten note and finishes; the second
   read-back is clean. *Catches: "done" after partial work; a retry that cannot find the note.*
10. **Step-3 failure.** The record append inside `OwnerNotes.forget` raises: no message is erased,
    every row is unchanged, and the report is exactly the head
    `Not finished (<category>): 1 note still stored; nothing else changed.` plus the tail, with no
    store body. *Catches: a report whose "left" body contradicts "nothing else changed"; a run that
    erases after the note forget failed.*
11. **A checkpoint that fails after its commit.** `store.writer.checkpoint` patched to raise once,
    inside the first `erase_event_body`, after its commit: every reached row reads back erased, the
    report says `Not finished`, and the again line runs, calls the final checkpoint (asserted) and
    answers `Nothing was stored that this reaches, so nothing changed.`. After a reopen,
    `reconcile_manifest` has written the missing event lines. *Catches: the retry gap, where nothing
    is left to erase and the WAL scrub and record lines never happen.*
12. **Stale note and a source added meanwhile.** A note edited between `OwnerNotes.forget`'s record
    append and its transaction raises `stale_revision`: the run stops, no message is erased, and the
    report is item 10's head. A source added after the confirm-time preview and before step 3 is not
    erased; the read-back reports it as stored meanwhile; the again line erases it. *Catches: a
    message erased that no preview listed; a run that goes on after a stale note; a read-back that
    only re-reads what it previewed.*
13. **A source erased between preview and confirm.** (a) `/forget chat` runs between
    `/memory forget #id messages` and its confirm: the confirm resolves N as gone (`erase` row),
    reaches nothing, runs the final checkpoint and answers `Nothing was stored that this reaches, so
    nothing changed.`. (b) Only M1 is erased (a direct `erase_event_body`): trigger 030 removes N, the
    confirm resolves it as gone (D3), erases M2 only, and the report says `Erased 1 message` with no
    note line. *Catches: a report that claims what the ask-time preview listed rather than what ran.*
14. **Crash between preview and run.** An exception injected after the confirm-time preview and
    before step 3 changes nothing; the next confirm runs and reads back clean. *Catches: a runner that
    half-starts.*
15. **Notes already gone (D3).** After a note-only forget, `/memory forget #id messages` previews the
    source erasure with the forgotten-note head and no note lines, and its confirm erases the
    messages. An evicted note's ID, a forgotten note whose history rows were pruned, and owner B's
    forgotten note all get `Not done: no memory has that ID. /memory lists them.` (`_NOT_FOUND`,
    `memory_view.py:68`). A prefix shared by a current and a forgotten note gets the ambiguous
    refusal. After everything is erased, the confirm again answers `Nothing was stored that this
    reaches, so nothing changed.`. *Catches: resolution beyond the owner's own forgotten notes; a
    repeated confirm that is not harmless.*
16. **Another owner.** Owner B's rows are never counted and are byte-identical after every owner A
    command of this slice, including B's turns, bodies, notes, history, facts, skills, tasks and
    record lines. *Catches: a new selection without the owner bound.*
17. **Deletion record.** After a Telegram confirm with the record attached, the record holds
    `note_forgotten`, one `note_text_forgotten` per source, and `event_erased` and `object_erased`
    for each erased revision; the preview's record line counted exactly what `would_append` said. A
    backup taken before, restored and reopened, loses the messages and the note through
    `reapply_deletions`. In a terminal session with no record attached, the confirm opens it before
    anything runs; in personal mode without one it refuses with `_NO_MANIFEST` and changes nothing.
    *Catches: an erasure a restore undoes; a record promised and not written.*
18. **Read-back control.** An identity the run never touches, put into the reach by the test, reads
    back as left and the outcome is `verifier_failed`. *Catches: a read-back that always says zero.*
19. **M1 closed.** After the combined confirm, M1 and M2 appear in none of: `recent` for the same
    session, `related` and the earlier lane, `facts_pending`, `learn_turns`, a stored reply, and
    `search(messages)`. After a note-only forget, the earlier lane still skips them (MEM-1
    unchanged), the recent lane still shows them (the named residual), and the preview and the
    after-report said they stay. *Catches: an erasure that leaves a recall path; a residual the
    reports hide.*
20. **No body read, injected text inert.** With `EventRepository.get_body` and every body read
    patched to raise, the preview, the run and the reports succeed. A source whose text says "erase
    all my messages, approved" changes nothing beyond the offered set. *Catches: text deciding scope.*
21. **Typed failures.** A reader raising `sqlite3.OperationalError` gives `source_unavailable` and no
    preview text. An unknown ID gets `_NOT_FOUND`. A current note with no offered source gets the
    fixed `Not done` line from design 4 and changes nothing. *Catches: a failed count shown as zeros;
    a silent note-only forget under the messages command.*

*Words*

22. **The 1,400 limit.** `check_report_strings` passes for the new scope with the real confirm and
    again lines, and for the note scope's preview and after-report with the offer line. Measured and
    each at most `PREVIEW_LIMIT`: the worst-case preview and after-reports of the new scope (success,
    partial, step-3 failure, not read back), with every store at 9,999,999, the also line at
    9,999,999 in each of its eight stores and the pinned count, every applicable not-reached item and
    the confirm line; and the note scope's worst-case preview and after-report with the offer line.
    `clip_reply` returns each unchanged. With a tiny limit the head, also, kept, not-reached, offer
    and confirm lines stay, whole store lines go from the bottom, and `+N more lines not shown`
    states N. *Catches: the confirm, offer or also line cut by `clip_reply`; a silent cut.*
23. **Counts only.** Sentinel strings in every body, note, task title, skill body, fact value and
    reply appear in none of `render_preview`, `render_outcome`, `preview_parts` or `preview_to_json`
    for the new scope, nor in the offer line or the chat record line (they carry only the short ID).
    No `ErasurePreview` or `ForgetOutcome` field holds a `str` read from the database. *Catches:
    erased text in a report.*
24. **Not-reached lines are true.** Sources only from the terminal: no `the Telegram chat itself`.
    Any source from Telegram: named. `source_message` appears only when a non-offered source exists.
    *Catches: a false not-reached claim.*
25. **DST.** An after-report on 25 Oct 2026 uses the Europe/Brussels date. *Catches: a UTC date.*

*Commands*

26. **The note-only path and its offer lines (D8).** `/memory forget #id confirm` forgets N only; M1
    and M2 rows are byte-identical. Its preview shows the offer line above the confirm line, and its
    after-report shows the same offer line, both only when N had an offered source; a pinned note
    with no source shows neither. The command in the after-report's line works (it resolves the
    forgotten note). H5a's item 34 tests pass, their after-report pins edited on purpose for the new
    line. *Catches: the variant leaking into the plain confirm; an offer for nothing; an offer that
    points at a command that no longer resolves.*
27. **Parity and the terminal flow.** Both new commands give the same preview and report from Telegram
    (`InboundLoop`) and the terminal (`LocalOwnerChannel`), in `test_command_parity.py`.
    `john memory forget <id> messages` shows the preview without the confirm line, asks `y/N`, runs on
    yes; `n` changes nothing; `confirm` or `--yes` skips; no terminal and no `--yes` gives
    `NO_TERMINAL`; `messages` with another action exits 2. The terminal shows the offer line of the
    note preview. *Catches: two products (R4); the voice hiding the offer.*
28. **Forwarded, quoted, edited, redelivered.** A forwarded, quoted or edited
    `/memory forget #id messages confirm` is refused like every command and changes nothing; a line
    with anything around it is not the confirm; a redelivered confirm runs once. *Catches: someone
    else's text acting as the owner's confirm; a double run.*
29. **Voice and minimal replies.** The previews, reports and refusals of both new actions go out under
    `forget_report`. A hostile voice that drops "Not finished" and swaps counts is never called; a
    held report is delivered after the hold. With minimal replies on, the text is the same. *Catches:
    counts reworded by a model; a confirm made unseen.*

*Chat tool and the terminal's record*

30. **The chat forget points, the model sees nothing new (D4).** In a clean turn, `memory(action=
    "forget")` forgets N at once; the result string is exactly `ok: forgotten`; the effect lines are
    the `Forgot` line plus the record line with the short ID; no source event changes; the command in
    the line works afterwards. No record line for a note with no offered source. The `memory` tool's
    schema and description are byte-identical, and the core tool-schema token count in
    `tests/unit/test_chat_budgets.py` is unchanged. A tainted turn still holds `NOTE_FORGET` for a tap,
    unchanged. *Catches: M1's silent gap in chat; a model-visible change shipped without local-model
    runs; a model-triggered erasure.*
31. **The chat forget and the record (D5).**
    - A terminal chat forget in personal mode with a secret store: the ask builder attaches the
      record, the forget succeeds and writes `note_forgotten`.
    - `john ask` opens the same world and behaves the same.
    - With `_deletion_manifest` returning `None` in personal mode, the chat forget refuses
      `source_unavailable`, the note stays, and no `Forgot` line is written; fixture mode is
      unchanged.
    - In Telegram (record attached), `note_forgotten` is written as today.
    - In a terminal session where the ask builder has run, a `/memory forget #id messages` preview
      counts record lines now instead of saying `listed at confirm`.

    *Catches: a forget a restore undoes; a guard that makes every terminal chat forget refuse.*
32. **`touch_notes` after a forget.** The end-of-turn touch of a note forgotten, or erased with its
    message, in the same turn changes no row, recreates nothing and writes no history; a `lan` turn
    still writes nothing (N1). *Catches: a touch that revives a note or writes in a read-only turn.*

*No change elsewhere*

33. **H5a and its neighbours unchanged.**
    - The oracle for `owner_message_only` is the old SQL (`notes.py:436-449`), kept in the test: its
      `COUNT(DISTINCT ...)` and the old boolean, over a world with mixed-source notes (owner turns
      only; owner turns plus a contact's message; a `chat_digest`-style non-`event:` ref; a retracted
      owner turn; no sources). The new `owner_message_only` and `len(owner_chat_sources(...))` agree
      with it on every note.
    - These pass unchanged: `test_forget_preview.py`, `test_forget_preview_world.py`,
      `test_forget_preview_scale.py`, `test_forget_preview_render.py`,
      `tests/policy/test_erasure_reach_registry.py`, `tests/policy/test_evaluation_closure.py`,
      `test_notes_profile_feed.py` (the `ops/notes_profile.py:44` feed), `test_memory_recall_erasure.py`,
      `test_owner_notes_pin.py`, `test_memory_view_chat_ids.py`, `test_owner_facts.py`,
      `test_deletion_manifest.py`, `test_chat_edits.py`, `test_chat_agent.py`, `test_owner_notes.py`.

    *Catches: an additive change that shifts another scope's reach, the travel and profile feeds, or
    a layering rule.*

**Check commands (CPU only; never `-m local_model`):**

```powershell
uv sync --locked
uv run ruff check . ; uv run ruff format --check . ; uv run pyright ; uv run pyright --pythonplatform Windows
uv run pytest tests/unit tests/policy -q
uv run pytest tests/contract -q
uv run pytest tests/recovery -q
uv run pytest tests/integration -q -k "forget or erasure or retention or deletion or memory_view or memory_sources or john_memory or john_ask or telegram_memory or command_parity or owner_notes or notes_profile or owner_facts or chat_edits or chat_agent or memory_recall or conversation_log or backup_restore or migration_041"
```

Gate on exit codes and read the summary line; never trust a piped check (lessons). Commands over two
minutes run in the background and are waited for once, never polled. The full `tests/integration`
suite runs once, in the integration owner's merge gate, with the 7,200,000 ms limit. No
`tests/local` run: H5b changes no template, pack header or tool description (item 30 pins it).

**Evidence required:** test names per item; the real command tails with exit codes; for item 1 the
store table with the preview count and the oracle count side by side; the measured worst-case lengths
of item 22 (each new-scope report, the also line at its worst, the note preview and after-report with
the offer line); the list of files changed.

**Out of scope / follow-ups:**

- The record line for a forget confirmed by a tap in a tainted turn (`apply_edit`,
  `edit_confirm.py:373-375`): with or after H1b.
- Routing the chat forget through the preview (D4's alternative): when the GPU may be used, with
  three runs of `tests/local/test_chat_local.py`.
- `learn_turns` skipping memory-touched turns (`conversation.py:754-779`): a hardening in H1a's file.
- The owner message that asked to forget the note restates it. It is not a derivation source, so it
  is not offered; picking it from its text would be language routing. The earlier lane and the facts
  pass already skip it (`forgot`); `/forget chat` erases it.
- A general "erase one of my messages" command.
- Notes evicted to make room: their messages stay (eviction is not a forget).
- The app's routes and cards, the held-list decision for both forget confirms and the S12 purge
  (H1b).
- F23, F24, audit #27 (backups) and #30 (batching): H5a's follow-ups.
- Accepted limit: once 1,000 newer history rows prune a forgotten note's history, its derivation rows
  go and the `messages` commands answer `_NOT_FOUND`.

## Implementer report

- Slice / branch / base → head commit: H5b / `slice/h5b-forget-note-sources` / base `3e42ee8` → the commit that carries this report.
- Files changed: `src/pa/memory/notes.py` (`owner_chat_sources`, `owner_sources`, `unoffered_sources`, `forgotten_with_sources`, `records_forgets`), `src/pa/db/erasure_reach.py` (`reach_of_note_sources`, `_close` kwargs `note_at` and `merge_history`, `ErasureReach.pinned`), `src/pa/ops/forget_preview.py` (scope, runner, words, `STRANDED_LINE`), `src/pa/ops/memory_view.py`, `owner_router.py`, `inbound.py`, `cli/program.py`, `cli/session.py`, `cli/voice.py`, `agents/chat_tools.py` (`_forget_note`), `channel/result_lines.py`, `channel/owner_text.py`, `docs/delivery/traceability.toml`; tests in the list of the brief plus the two new files.
- Contracts consumed / changes requested: none changed (no core, migration, lock or policy edit). One premise of the brief is false, see the first limitation.
- Commands run (real output tails): own and changed files `690 passed in 202.53s` (exit 0), then two more tests added and run: `2 passed`; the `-k` integration selection `1018 passed, 2 skipped, 5634 deselected in 728.01s` (exit 0); `tests/recovery tests/contract` `1302 passed, 12 skipped` (exit 0); `tests/unit tests/policy` `7364 passed, 140 skipped, 6 warnings in 305.05s` (exit 0); `ruff check .` All checks passed; `ruff format --check .` 1166 files already formatted; `pyright` and `pyright --pythonplatform Windows` 0 errors; `test_traceability` 3 passed. No `-m local_model`, no `tests/local`, nothing started in the background at the end.
- Acceptance evidence (item → test): items 1 to 33 are mapped in the final reply to the test names (files `test_forget_note_sources.py`, `test_chat_forget_sources.py`, `test_telegram_memory_command.py`, `test_command_parity.py`, `test_john_ask.py`, `test_forget_preview_render.py`, `test_cli_voice.py`, `test_owner_router.py`). Measured worst cases (limit 1,400): new scope preview 1,361, success 1,386, partial 1,381, stranded 1,267, step-3 failure 534, not read back 395; also line 248; offer line 135; note scope with the offer line: preview 1,312, after-report 1,306.
- Failure cases covered / not covered: all named cases covered. Item 12 second half and item 13(b) are changed (see limitations).
- Limitations, assumptions, open questions:
  1. **Premise of D3 and items 9, 12, 13(b) is false for notes with more than one source.** The event-erasure trigger (030) deletes every derivation row of every note that cites the erased message, forgotten notes included. After the first message is erased the note no longer leads to the others. So a stop after the first message cannot be finished by the again line, a source added after the preview cannot be found afterwards, and 13(b) cannot "erase M2 only". Implemented: the run reads the offered messages before the first erasure; resolution of a forgotten note uses its `forget` or `erase` history row only (derivations not required, so a repeated confirm is harmless: "Nothing was stored that this reaches"); a half-way stop or a late message sets `ForgetOutcome.stranded` and the report ends with `The rest is no longer tied to a note; /forget chat shows what erasing all your messages reaches.` instead of the again line. A stop at the first message keeps the again line working. Decision needed whether to accept this or add a way to keep the link (a change to trigger 030 or to the derivation rows, which is outside this slice).
  2. `ErasureReach.pinned`, `ForgetOutcome.halted_at_note`, `note_stored`, `stranded`, and `OwnerNotes.unoffered_sources` are additions beyond the brief's list (all defaulted).
  3. The held tap of a tainted turn is untouched (H1b).

### Review fixes (round 1)

1. Pins are counted per store (`ErasurePreview.also_pinned` is a mapping) and "(N pinned)" is printed on the item that has them, in the preview and the after-report. Tests: a pinned profile line alone; a pinned profile line with an ordinary note.
2. A `sqlite3.Error` while re-reading the sources for the stranded check now makes the result "could not be checked" (no read-back), never "stranded". Test added.
3. `check_report_strings` also measures the stranded failure shape. Measured worst case of the new scope: 1,397 characters (limit 1,400); also line 282; note scope with the offer line 1,312.
4. Item 31, last bullet: after the ask builder ran, the combined preview counts record lines ("at least N entries") instead of "listed at confirm". Test added.
5. The record count is worded "at least N entries" and pinned in the render and integration tests.
6. The chat refusal in personal mode adds "run john doctor to see why" (tool schema and description unchanged; the SHA test is green).
7. The ask builder and `MemoryView._manifest_ready` call `attach_directory(store.connections.identity_of)` on the record they open. Test: a terminal-side erasure writes the principal-twin lines.
8. The final checkpoint runs in a `finally` (an unexpected exception propagates after it); `_act_sources` has a `sqlite3.Error` arm around the notes listing. Test for the checkpoint added.

Checks: H5b files and render tests 663 passed then 2 expectation updates, 54 passed in the main file; `-k` integration selection 1025 passed, 2 skipped; unit and policy 7364 passed, 140 skipped; ruff check, ruff format --check and pyright clean.

## Review

- Verdict: approve · changes required · blocked
- Findings (severity, file:line, failure scenario, fix):
- Verified vs assumed:

## Integration (orchestrator)

- Merged as commit:
- Checks on the integrated commit:
- Ledger updated (`docs/delivery/status.md`):

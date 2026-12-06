# Slice MEM-1 — John remembers what was said

## Brief

| Field | Value |
|---|---|
| Package / tasks | Teacher notes "the project is too simple" and "show the stored memory". Deep review 18 Nov ([deep-review-2026-11-18.md](../delivery/archive/deep-review-2026-11-18.md)) section 4.4: F27 (memory lanes off in the default profile), F25 (a failed or empty search reported as "none matched (complete)"), and the digest part of F28 (least recently used). F26 and the `search(history)` scope are follow-ups. Rules: [AD-30](../decisions/AD-30-john-ai-chat-agent.md) sections 4 and 11.1, [AD-31](../decisions/AD-31-whatsapp-process-then-forget.md) section 4. Builds on D4.11 (conversation log), D3.21 (chat digest) and D4.19a (note touch) |
| Human owner / reviewer | Rodrigo; three-layer review (blind, edge, acceptance) plus security review (retrieval, taint, erasure, prompt) |
| Base commit | Effective base `1d6a961` (`integration/teacher-improvements`, which contains DR1a and DR1c). This brief branch merged that tip before the readiness amendments |
| Branch | `slice/mem1-memory-recall` |
| Mode | fixture only. Synthetic data in temporary databases; offline `FunctionModel` / `TestModel`; no live account, no model call, no GPU |

**Readiness review.** Verdict: "ready with changes". The orchestrator's decisions and the required
changes are folded in below: D5, D6 and D7 are decided, and the acceptance list is extended.

**Start condition (met).** DR1a is merged into `integration/teacher-improvements`, so the slice can
start from `1d6a961` or a later tip of that branch.

- MEM-1 runs beside TV2-b; they share no file.
- TV2-a starts after DR1b. TV2-a and MEM-1 share one file, `src/pa/agents/chat_tools.py`: TV2-a
  edits the `task_update` actions there, and MEM-1 edits only the `search` function, its scope
  literal, the `lexical_messages` call and imports. Whichever of the two merges second resolves the
  `chat_tools.py` import block.
- Checked against the TV2-a and TV2-b allowed paths and against the DR1b branch diff
  (`channel/inbound.py`, `channel/commands.py`, `channel/telegram.py`, `ops/runtime.py`, ...): no
  other path is shared.
- The AD-36 app slices on `integration/john-app` edit `src/pa/app.py`. MEM-1 does not touch it.

Line numbers below are from `1d6a961` and will move.

**Traceability.** The `MEM-1` entry (status `not_started`) is added to
`docs/delivery/traceability.toml` with this amendment. The slice edits only that entry.

**How to read [decision].** Each owner choice is marked **[decision]** with a recommendation. The
slice implements the recommendation unless the integration owner records another choice in this
brief before the slice starts. Choices the orchestrator already made are marked **decided**.

**Why (verified on `1d6a961`; the review's line numbers were on `38e2b94`):**

- **The default profile.** `Settings.retrieval_profile` defaults to `lexical`
  (`src/pa/ops/config.py:256-262`). The chat wiring builds `AskRetrieval` only when the hybrid
  index exists (`src/pa/app.py:929-939`). The default pack gets `retrieval=None` and the lexical
  `EvidenceRetriever` (`:962-971`). So there is no typed-memory recall, `search(memory)` is refused
  (`src/pa/agents/chat_tools.py:1279-1283`) and there are no neighbouring messages.
- **Past conversation.** The pack shows the last `MAX_RECENT_EXCHANGES = 3` exchanges of the
  current session (`src/pa/agents/chat_context.py:105`, `_recent` at `:896-919`).
  - `ConversationLog.related` (`src/pa/memory/conversation.py:490-522`) is an owner-only FTS5
    search over every session. Its only callers are in `tests/integration/test_conversation_log.py`:
    D4.17c (`ba5b84fc`) removed the old ask path that used it.
  - So after `/new`, or three exchanges later, nothing the owner said reaches the model.
- **The chat digest.** The digest step spends one model call per closed WhatsApp window
  (`src/pa/ingest/digest.py:282-409`, writer at `:377`). Retention waits for it before it drops the
  raw text (`src/pa/db/retention.py`, module docstring and `digest_done_sql`).
  - Its reader `digest_items` (`src/pa/memory/digest.py:306-354`) is called only by the memory
    view's counts and export (`src/pa/ops/memory_view.py:229`, `:250`, `:326`), never by the chat.
  - After the grace period the raw text and its chunks are gone. The digest lines are then the only
    trace of what was said in a chat, and no chat turn can reach them.
- **F25, honest results.** In the lexical lane:
  - `lexical_messages` returns `[]` when the message has no searchable word
    (`chat_context.py:252-254`) and swallows every search error (`:269-270`);
  - `_message_hits` then reports the search as complete (`:886`), and the pack says
    `Messages: none matched (complete).` (`:844`);
  - the `search` tool sets `complete = True` on the same branch (`chat_tools.py:1262-1277`) and
    answers `0 results (search complete, nothing found)` (`:1310-1312`): an empty success;
  - the hybrid branch's own `except` reports a failure as `none matched (the index is not
    complete)` (`chat_context.py:871-872`).
- **F28, touch.** Already fixed on this base. `ChatAgent._touch_rendered_notes`
  (`src/pa/agents/chat.py:527-543`, called at `:608`) touches the notes the final pack renders
  (D4.19a, `tests/integration/test_owner_notes_lru.py`). What is still oldest-written is the digest:
  `_make_room_in_chat` evicts by `last_used_at` (`memory/digest.py:254-303`), and nothing touches a
  digest line, because nothing reads one.
- **F26.** Neither the lexical scope (`src/pa/memory/retrieval.py:116-153`) nor the chunk index's
  eligibility (`src/pa/memory/chunk_index.py:149-153`) reads `source_heads` (migration 019,
  `:63-75`), so both revisions of an edited message stay searchable. The review's
  `retrieval.py:286` now points into `Neighbour`; the scope is the place.
- **The migration 026 time range.** `AskRetrieval.message_search` takes no range on this base
  (`src/pa/agents/ask_memory.py:191-206`). The lexical scope filters on `observed_at`
  (`retrieval.py:135`, `:148`), not on the sent time. Nothing in the chat gives a range.
- **Accents.** `conversation._words` (`:152-153`) only casefolds, while the conversation FTS table
  uses `unicode61 remove_diacritics 2` (migration 025, `:51-52`). The search finds an earlier
  "reunião" for "reuniao", but an overlap check built on `_words` alone would then drop it.

**Goal (one sentence):** in the default `lexical` profile, the chat pack recalls the owner's own
earlier messages that match the new one and counts what John kept from chats that matches it, the
`search` tool reads those chat lines, and every search that fails or has nothing to search says so
with a typed category. All of it fits the existing pack budget and disappears exactly when its source
is erased, forgotten or evicted.

**Allowed paths:**

- `src/pa/agents/chat_context.py`:
  - `lexical_messages` returns a typed outcome (design 4);
  - `_retrieval_section` and `_message_hits`: the honest lines;
  - `_recent_section` (`:956-1001`): it also returns the owner seqs it rendered, so the earlier lane
    excludes only those (design 1);
  - new `_earlier_section` and `_chats_section`, their constants and their `SHARES["earlier"]` and
    `SHARES["chats"]` entries;
  - `build`: the two new drafts appended last, `earlier` then `chats`;
  - the module docstring's section list, and `__all__`.
- `src/pa/agents/chat_tools.py`: `search` only, meaning the `chats` scope, the typed failures of the
  lexical branch and the touch of shown digest lines. Also the `lexical_messages` call site and
  imports. The tool's description at `:1687` stays as it is.
- `src/pa/memory/conversation.py`: one public helper, `recall_terms(text)`, that exposes the log's
  own term builder (`_words`, de-duplicated, in order), so a caller can tell "no searchable words"
  from "nothing matched". `related` and the stop-word set stay unchanged.
- `src/pa/memory/digest.py`: one new reader, `matching_digest_items` (design 3), and the corrected
  module docstring (design 6). `digest_items`, `write_digest_items`, the line format and eviction
  stay unchanged.
- `docs/delivery/traceability.toml`: the `MEM-1` entry only.
- Tests:
  - new `tests/integration/test_memory_recall.py`, `tests/integration/test_memory_recall_erasure.py`
    and `tests/integration/test_memory_recall_wiring.py`;
  - appended to `tests/integration/test_chat_context.py`, `tests/integration/test_conversation_log.py`,
    `tests/unit/test_chat_budgets.py` and `tests/unit/test_digest.py`;
  - `tests/integration/test_chat_honest.py`: `chats` added to the scope-marker loop at `:155`;
  - appended helpers in `tests/integration/chat_support.py` (for example a digest-seeding helper).

**Frozen contracts consumed:**

- `pa.core` unchanged: `ErrorCategory` (`invalid_input`, `source_unavailable`, `stale_revision`),
  `TrustedContext`, `RetrievalQuery`, `EvidenceSearchResult` and `IndexStatus`.
- The schema unchanged: migration 025 (`conversation_turns`, its FTS table and its erasure
  triggers), migrations 029 and 030 (owner notes, derivations, the note and reply erasure
  triggers), migration 019 (`source_heads`).
- `ConversationLog.related`, `recent`, `live_cited` and `forget_all`; `OwnerNotes.touch`,
  `evict_digest_lines` and the eviction order; `write_digest_items`, `DigestKind`, `Relation` and
  the line format; `require_digest_writer`.
- `TurnState.supply`, `taint`, `alias_for` and `cited`; `clip_shown`, `guarded` and
  `MAX_RESULT_TOKENS = 600`.
- `PACK_BUDGET = 2_250`, `MIN_TOOL_RESULT_ROOM = 1_000`, the existing `SHARES` values and the
  allocator's rule (whole sections dropped from the bottom of the draft list).
- `CHAT_BUDGET` (6,144 input), `ChargedChatModel`'s count before every request, and the episode
  budget (8 calls, 120 s).
- `question_terms` (`pa.agents.ask_reference`), and `content_words` and `fold`
  (`pa.memory.stopwords`), used, not changed.

**Forbidden in this slice:**

- Core types, migrations, `pa.db`, `uv.lock` and action policy. If a contract change seems needed,
  stop and report.
- The modules hashed by the evaluation freeze (`RETRIEVAL_SOURCES`,
  `src/pa/evaluation/sut_freeze.py:62-68`): `pa.memory.retrieval`, `pa.memory.dense`,
  `pa.memory.fusion`, `pa.agents.context_builder` and `pa.agents.runtime`. Any edit is a re-freeze,
  and TV2-b owns `runtime.py`.
- The shared tokenisers and the hybrid lanes: `pa.memory.chunk_index`, `pa.memory.stopwords`,
  `pa.agents.ask_reference`, `pa.agents.ask_memory` and `pa.memory.memory_index` (D4.13 lesson).
- `src/pa/agents/templates/john.agent.md`. It is at its 600-token cap, and one word changes the 4B
  model's behaviour (lessons, 8 Nov).
- `src/pa/app.py`, `src/pa/ops/config.py`, `src/pa/ops/ask_compose.py` and `src/pa/agents/chat.py`.
  The design needs no new setting and no new wiring: `ChatContextReader` already holds the store
  and the conversation log, and `ChatEnv` already holds the store and the notes.
- A `history` scope on `search` (decided, D6), or any other new scope or tool parameter.
- `src/pa/memory/notes.py`, `src/pa/ingest/digest.py`, `src/pa/db/retention.py` and
  `src/pa/ops/memory_view.py`.
- Every TV2-a and TV2-b path except the agreed `search` hunk of `chat_tools.py`.
- Changing `PACK_BUDGET`, `SCHEMA_BUDGET`, `MIN_TOOL_RESULT_ROOM`, `MAX_RESULT_TOKENS`, an existing
  share or the allocator's drop rule.
- A model call. A new regex, keyword, stop-word or phrase list over the owner's or the model's words:
  the lanes use the existing term builders (`conversation._words` through `recall_terms`, and
  `question_terms`), plus `fold`. `chat_context.py` and `chat_tools.py` stay inside
  `tests/policy/test_chat_boundaries.py` (no `re`, no literal word lists).
- Rendering digest free text in the pack. Giving a digest line or an earlier message an alias.
- Live calls and GPU runs.

**Orchestrator contract (before the slice):** none. No core type, migration, `uv.lock` or
action-policy change is needed. A contract change would be needed only in these cases:

- D2's alternative as written (showing John's earlier reply and supplying that reply's own
  references) needs none. Only a variant with a reply-to-reply reference (a `turn:` cited kind)
  would need a migration, with a trigger that blanks a reply when a reply it showed is blanked. The
  `CITED_KINDS` sets in `conversation.py:67` and `chat_state.py:42` are not core, but the trigger is
  schema.
- A full-text index over digest lines, if the scan bound in design 3 proves too small, needs a
  migration. It is not needed at the 120,000-character cap.
- F26 (follow-up) needs no migration, since `source_heads` exists, but it edits a frozen retrieval
  source.

The traceability entry is added with this amendment; nothing else is needed before the slice.

**Design, fixed:**

1. **Lane A: earlier messages to John (the `earlier` section).**
   - `_earlier_section(ctx, query, rendered_recent, before_seq)`, where `query` is the cleaned
     message the retrieval section already uses (`clean_text(strip_special(message),
     MAX_QUERY_CHARS)`).
   - Terms: `recall_terms(query)[:MAX_SEARCH_TERMS]`. No terms gives the coverage line
     `Earlier messages to John: not searched (no searchable words in this message).`
   - Candidates: `log.related(ctx, query, MAX_RELATED, exclude=rendered_recent,
     before_seq=before_seq)`.
     - `rendered_recent` is the set of owner seqs that `_recent_section` actually rendered. An
       exchange that `_recent` returned but the recent share cut for space can still be recalled.
       If the allocator later drops `recent` whole, `earlier` and `chats` were dropped before it,
       so nothing is shown twice.
     - Every session counts, including turns from before `/new` (D4.11: "a past session stays
       retrievable"), and turns from Telegram and from the terminal (`CLI_CHAT_ID`) alike.
     - The current message is never its own match: both transports store the turn first and pass
       its seq (`src/pa/ops/ask_compose.py:146-147`).
   - Relevance floor: both sides are folded with `pa.memory.stopwords.fold` (no combining marks,
     casefolded), the query terms and the candidate's own `recall_terms`. A candidate is kept when
     they share at least `min(2, len(terms))` words. This matches the FTS table's
     `remove_diacritics 2`, so "reuniao" keeps an earlier "reunião" and the other way round. It is
     the precedent of `ask_reference` ("share at least two of the question's content words, one when
     the question has one"); it counts overlap and judges no wording.
   - Liveness: a kept candidate must pass `log.live_cited(ctx, (f"event:{turn.event_id}",))`
     (retained and not retracted).
   - Rendering: the best `MAX_EARLIER_EXCHANGES` (D3: 2) by the log's order, then shown oldest
     first, under a code header:
     - each line is `<Brussels date> <weekday>: <untrusted(owner text, EARLIER_TEXT_CHARS)>`, with
       `EARLIER_TEXT_CHARS = 200` (D3);
     - the date is the owner turn's `created_at` (the transport's sent time, clamped) shown in
       Europe/Brussels, date and weekday only, so the repeated hour of 25 Oct cannot mislead;
     - the owner's words only (D2). John's earlier replies are not shown.
   - Share: `SHARES["earlier"] = 300`, enforced like `recent`. Whole exchanges are added best first
     while they fit. The rest is counted as `at least N more earlier messages match (not shown)`:
     "at least", because `related` stops at `MAX_RELATED = 8` before the floor and the liveness
     check. Other coverage lines: `none matched this message` and `could not check right now` (a
     `PaError` or `sqlite3.Error` from the log). The pack still builds after a failure.
   - Refs: each shown exchange supplies `event:<owner turn event_id>`, so the stored reply cites it.
     Nothing is adopted: no alias, no `earlier` entry, no reply plan is read. The pack supplies a
     section's refs only when the section is kept (`chat_context.py:449-457`), so a dropped
     `earlier` section leaves no `event:` ref in the reply.
   - Trust: owner-authored text (AD-30 11.1). It never taints and is marked `personal`, so minimal
     replies apply.
   - Order: `earlier` is the second-to-last draft in `build`'s list (`chat_context.py:421-432`),
     after `work` and before `chats`.
2. **The `chats` section: the digest count line.** It is its own draft, the last in `build`'s list,
   so the allocator drops it before `earlier` and long before `work`. That is why the line is not in
   `retrieval`: `retrieval` outranks `work`, and a line there could push `work` out.
   - Share: `SHARES["chats"] = 60` (the line is 47 tokens measured). The line is bounded by
     construction, since kinds are a closed set of four.
   - The section is empty, so no section is rendered, when no message source is connected. The
     retrieval section already says so (`chat_context.py:812-815`).
   - The line is built from the owner's message through `question_terms`, the same terms as the
     message lane, and `matching_digest_items` (design 3):
     - `What John kept from chats: N may match (person 1, plan 2); read them with search (chats).`
       Kinds are a closed set, so code may render them (AD-31 section 4);
     - otherwise `none kept`, `none matched`, `not searched (no searchable words in this message)`
       or `could not check right now`, with `(not complete)` when `complete` is False.
   - No digest text, no `with_whom` and no `when`. No ref is supplied, as the `Messages:` count line
     supplies none. The pack is not tainted.
   - It works the same in the hybrid profile: it does not depend on `AskRetrieval`.
3. **Lane B: what John kept from chats (the digest).**
   - **The reader.** `matching_digest_items(store, ctx, terms, *, connection_ids, limit,
     scan_limit=2_000) -> DigestMatch`, in `memory/digest.py`.
     - `require_digest_writer(ctx)`. Empty `terms` is `invalid_input`. Only `ctx.owner_id`'s lines
       are read.
     - One reader query takes the owner's `info`/`chat_digest` lines, newest first, up to
       `scan_limit + 1`. A line is eligible only when at least one of its source events:
       - is retained and not retracted;
       - sits on one of `connection_ids`;
       - and its connection row has `state = 'active'` (joined in the query, so a caller that passes
         a paused connection still gets nothing from it).

       `MemoryIndex._in_scope` (`memory_index.py:278-292`) checks only the connection ID; this rule
       is stricter on purpose. A disconnected or paused source's lines are neither counted nor
       shown, as its messages are not.
     - Match: the line's text, `with_whom` and `when` are split into letter-or-digit runs of 3 to
       40 characters with a character-class loop (no pattern, like `ask_reference._words`) and
       folded with `fold`. A line matches when it shares at least `min(2, len(terms))` words with
       `terms`. Rank: shared count, then newest.
     - `DigestMatch` holds:
       - the entries (at most `limit`, with their sources as `digest_items` builds them);
       - `matched`, the total;
       - `kinds`, a count per `DigestKind`;
       - `complete`, which is False when more than `scan_limit` eligible lines exist.
     - No text is logged.
   - **The tool.** `search(chats)` is the only new scope (D6):
     - terms from `question_terms(q)`; none is `invalid_input`; a store error is
       `source_unavailable`;
     - rows are `chat note | <kind>[ (<relation>)] | <untrusted(text, 160)>[ | when:
       <untrusted(when, 60)>][ | with: <untrusted(with_whom, 60)>] | <cites an owner message, or
       from a chat> | kept <Brussels date>`. The label comes from the code-computed `from_owner`,
       never from the model;
     - each row's refs are `note:<id>` plus up to four `event:<source>`, the `memory_item`
       precedent (`ask_memory.py:92-117`), so erasing any of them erases the reply;
     - any returned row taints the turn: `state.taint("search (chats) returned text read from
       other people's chats")`. Lines that cite an owner message taint too, because every digest
       line was written by a model that read other people's messages (`memory/digest.py:13-16`);
     - the head is `search chats: N results`, plus `(search complete, nothing found)` only when
       `complete` holds and nothing matched, and `(not complete)` otherwise;
     - it works the same in the hybrid profile, and the `LOCAL_SCOPE_LINE` marker applies as for
       every local scope.
   - **Touch.** After `clip_shown`, the tool touches the note IDs of the rows it kept, through
     `env.notes.touch` in a separate `env.blocking` call (its own short writer transaction, never
     inside a read or a model call). Only when `env.edits_enabled`. A failure is logged by class
     name and the result is still returned. This makes the per-chat eviction least recently used for
     digest lines, the digest half of F28. The notes half is D4.19a.
4. **Honest results, F25.** `lexical_messages` returns a frozen record
   `MessageHits(items, complete, failure)`:
   - no terms (`question_terms` empty): `failure = INVALID_INPUT`, no items;
   - every attempt raised: `failure` is the first failed attempt's category (a `PaError` keeps its
     own, `sqlite3.Error` is `SOURCE_UNAVAILABLE`, `ValueError` is `INVALID_INPUT`), no items;
   - an attempt raised but a later one found items: the items, `complete = False`;
   - otherwise `complete` holds only when every attempt that ran reported `IndexStatus.COMPLETE`
     and no selected connection was unavailable. `IndexStatus.INCOMPLETE` and
     `IndexStatus.STALE` both make it False. Today it is always True.

   Pack lines (`_retrieval_section`):

   | Outcome | Line |
   |---|---|
   | no searchable words | `Messages: not searched (no searchable words in this message).` |
   | failed | `Messages: the search failed (<category>); whether any message matches is unknown.` |
   | items | today's line, with `(complete)` or `(the index is not complete)` |
   | nothing found | `Messages: none matched (complete).` only when complete; otherwise `(the index is not complete)` |

   The hybrid branch's `except` (`chat_context.py:871-872`) gives the failed line too. What
   `AskRetrieval` swallows internally stays as it is (out of scope).

   Tool (`search(messages)` in the lexical branch): no terms raises
   `PaError(INVALID_INPUT, "the query has no searchable words; use other words")`, and a failure
   raises `PaError(<category>, "the message search failed; nothing is known about matches")`. Both
   reach the model as `error: <category> - ...` through `guarded`, never as an empty success. A
   partial result says `(index incomplete)`.

   A query whose words of three letters or more are all stop words still searches the message lane
   (the D4.13 rule in `content_words`, unchanged). The earlier lane's own builder drops them, so
   that lane reports "not searched". Each lane is honest about its own builder; no shared tokeniser
   changes.
5. **Budget.** Measured on `1d6a961` with the project's meter (`pa.agents.tokens.estimate_tokens`,
   through `tests/unit/test_chat_budgets.py`'s own `schema_tokens` and `skill_cost`, by a scratch
   script that swapped the `search` entry of `_SPEC`; not committed):

   | Request part | Today | After MEM-1 |
   |---|---|---|
   | Input limit (`CHAT_BUDGET.input_limit`) | 6,144 | 6,144 |
   | Template (`john.agent.md`) | 600 (its cap) | 600 (not edited) |
   | Core tool schemas (`SCHEMA_BUDGET` 2,000) | 1,961 | **1,967** (`chats` costs +6) |
   | Pack (`PACK_BUDGET`) | 2,250 | 2,250, unchanged |
   | Left for the message, framing and tool results (floor 1,000) | 1,333 | 1,327 |
   | Left with flight-search read (floor 700, `test_chat_budgets.py:151-165`) | 774 | 767 |
   | Left with web-search read (floor 700) | 753 | 747 |

   For comparison, `chats` plus `history` measured 1,971 (+10).

   **Split with TV2-a (decided, D7).** MEM-1 adds only `chats` (+6). TV2-a gets the rest, measured
   after MEM-1:
   - core schemas at most 2,000, which leaves 33 tokens;
   - the skill-read floor at least 700, which leaves 47 tokens with web-search;
   - so 33 tokens are the binding room.

   | Section, in draft order | Share | Enforced | MEM-1 |
   |---|---|---|---|
   | chat, dates, sources | 150, 360, 200 | no (fixed lines) | unchanged |
   | notes, agenda, tasks | 480, 420, 300 | yes | unchanged |
   | skills | 160 | no | unchanged |
   | recent | 480 | yes | it also reports the seqs it rendered |
   | retrieval | 260 | no (bounded lines) | honest lines only, no new line |
   | work | 140 | no | unchanged |
   | **earlier** (new) | **300** | yes, whole exchanges | header 31 + 2 × 131 (200 Portuguese characters each) = 293 |
   | **chats** (new, last) | **60** | bounded line | 47 measured |
   | Sum | 2,950 | | 3,310, against the same 2,250 budget |

   The new lanes add no new budget. They take room inside the pack's existing 2,250 tokens, so the
   request's worst case is the same as today. Two counts precede every model call: the pack's own
   (each section is counted, `chat_context.py:434-445`) and `ChargedChatModel`'s count of the whole
   request, which refuses above 6,144 with `budget_exhausted` (`src/pa/agents/role_tools.py:202-207`).
   That second count is what stops Ollama's silent truncation.

   Degrade path, in order:
   1. inside a lane: whole exchanges while the share holds, the rest counted;
   2. a pack over budget: `chats` goes first, then `earlier` (`[omitted for room: chats,
      earlier]`), so neither can displace a section the pack showed before, `work` included;
   3. a tool result: clipped to 600 tokens in whole lines;
   4. the instructions (the template) are outside the pack, so no path drops them.
6. **Erasure.** Every lane reads the live tables at build time and keeps no copy. A reply that
   showed recalled text cites its source, so the existing triggers erase it:

   | Recalled | Erasure path | Trigger or code | Recall after | Reply that showed it |
   |---|---|---|---|---|
   | earlier owner message | `/forget chat confirm` (`ConversationCommands.handle`, `channel/commands.py:372-384`) → `OwnerProfile.forget_chat` (`memory/owner_profile.py:462`) → `ConversationLog.forget_all` (`conversation.py:910-939`): `erase_event_body` per message, then every turn deleted | 025 `erase_conversation_turns` (`:67`); FTS row by `conversation_turns_fts_delete` (`:59`); replies cascade | nothing | 025 `erase_cited_replies_on_event_erasure` (`:84`); `forget_all` deletes every turn |
   | earlier owner message | one message erased or retracted | 025 `:67`, `:84`, `:102` | gone | `[erased]`, by its `event:` ref |
   | digest line | per-chat eviction (`_make_room_in_chat` → `evict_digest_lines`), digest-wide eviction (`_make_room` in `OwnerNotes.save`), a source erased or retracted, "forget this chat" (`john sources exclude <chat> --forget` → `erase_chat`, `retention.py:133`) | 030 `erase_owner_notes_on_event_erasure` (`:83`) and `_on_retraction` (`:108`) delete the line when **any one** of its sources goes; every delete fires 030 `erase_cited_replies_on_note_removal` (`:46`) | not counted, not returned | `[erased]`, by `note:<id>`, and by `event:<source>` through 025 `:84` and `:102` |

   - **Shared digest lines.** A line that rests on chats A and B is deleted when A is forgotten.
     This is the conservative real behaviour of trigger 030, and acceptance item 26 asserts it.
   - The module docstring of `memory/digest.py` (`:7-11`) says that "forget this chat" removes only
     what that chat alone supports. The slice corrects that sentence to the trigger's behaviour,
     consistent with the docstring's own paragraph at `:22-25`. The orchestrator amends AD-31
     section 5 separately.
   - A count line supplies no ref, so evicting a line that was only counted blanks no reply.
7. **Trust.**
   - The earlier lane carries only owner turns of the control chat or the terminal (only `role =
     'owner'` rows are indexed, migration 025). A contact's message, and the owner's own message
     inside a WhatsApp chat, are source events. They stay a count in the `Messages:` line.
   - Recalled owner text and every digest field (`text`, `when`, `with_whom`) are quoted with
     `untrusted()`, so control tokens and fence tags are stripped.
   - Digest text reaches the model only through `search(chats)`, inside the turn's data fence, and
     taints the turn. After that, task and note changes are held for a tap and `task_create` is
     refused (D4.20, AD-30 11.1).
   - No lane reads or writes a time from words. Dates are code-formatted from stored aware UTC
     instants, in Europe/Brussels.
   - **Hosted model (AD-34).** With the Claude API on, the earlier lane adds the owner's own earlier
     words to what the provider receives. `search(chats)` sends digest text derived from
     third-party chats, exactly as `search(messages)` already sends message text. AD-34 admits the
     same inputs, so no new rule is needed.
   - **Excluded chats (decided, D5: a limitation).** `ChatExclusions`
     (`src/pa/connectors/whatsapp.py:196`) is a read-only reader. But it needs the WhatsApp folder
     under the data directory (`whatsapp_dir(settings.data_dir)`), and only `app.py` knows that
     (`src/pa/app.py:835`, `:1018`). `ChatContextReader` and `ChatEnv` receive no data directory,
     and the database path does not give it either: in fixture mode it lives under `fixture_dir`
     (`src/pa/ops/paths.py:37-39`).
     - So after `john sources exclude <chat>` without `--forget`, that chat's existing digest lines
       stay countable and searchable, as they already stay visible in `/memory`.
     - Acceptance item 34 pins this, and D5 stays a named follow-up.
     - Earlier messages are never from a WhatsApp chat, so exclusion does not apply to them.
8. **F26 and F28 in this slice.**
   - **F28 touch: fits, and only half is left.** The notes half is done (D4.19a). This slice adds
     the digest half (design 3, touch). It is in the file the slice already edits and uses the same
     seam and rules (edits on, its own short write, failure logged).
   - **F26: a follow-up (MEM-2), for five reasons.**
     1. The predicate belongs in `pa.memory.retrieval._scope`, a frozen evaluation source
        (re-freeze), while TV2-b is editing the freeze code.
     2. The same `_scope` serves exact reads by event ID for preparations, whose evidence may pin an
        older revision. The fix must apply to search only, and that is a behaviour decision.
     3. The hybrid chunk index, its dense lane and the neighbour lookup need the same predicate.
     4. Shared search predicates reach workflow memory and need the whole integration suite
        (D4.13 lesson).
     5. MEM-1's lanes read no source event (owner turns and digest notes only), so MEM-1 neither
        fixes nor worsens F26.

     Sketch for MEM-2, in search mode only: `NOT EXISTS (SELECT 1 FROM source_heads h WHERE
     h.owner_id=e.owner_id AND h.connection_id=e.connection_id AND h.provider_id=e.provider_id AND
     h.event_id<>e.event_id)`.

**Decisions:**

- **[decision] D1. Is the digest lane on by default?** Recommendation: yes, with no setting. It
  makes no model call and puts no text in the pack (AD-31 section 4). Without it, the digest is
  written for nothing. Alternative: a `PA_CHAT_DIGEST_RECALL` setting, off by default; it touches
  `ops/config.py` and `app.py`, which the AD-36 app slices edit.
- **[decision] D2. What does an earlier exchange show?** Recommendation: the owner's words only,
  with the date. Alternative: also John's reply, clipped to 160 characters, when its turn was
  untainted, answered and `live_cited`. The reply's own cited refs would then be supplied, at most
  24, or the reply is withheld. That is about 95 more tokens per exchange, so only one exchange
  would fit the share.
- **[decision] D3. How many earlier exchanges, and how long?** Recommendation: two, 200 characters
  each, share 300, across every session, with an accent-folded relevance floor of `min(2, terms)`
  shared words. Alternative: three of 120 characters.
- **[decision] D4. Time ranges?** Recommendation: none in MEM-1. If wanted later, the shape is a
  typed `from_day` and `to_day` (`date`) pair on `search(chats)`:
  - range-checked (1970 to 2200, `from_day` ≤ `to_day`, at most 366 days, the lessons' date rule);
  - turned into aware UTC with `local_day_start` (Europe/Brussels);
  - tested on 25 Oct 2026.

  It costs schema tokens that TV2-a now holds. The message lane would need the sent time, which
  lives in the frozen `retrieval.py`.
- **Decided, D5. Excluded chats** are a stated limitation and a named follow-up (design 7).
- **Decided, D6. `search(chats)` only.** `search(history)` is deferred to a follow-up for the
  schema budget. The pack's `earlier` lane is the only recall of earlier messages in MEM-1, so its
  "at least N more" line has no tool to read them yet.
- **Decided, D7. The schema split** is the one recorded in design 5. MEM-1 spends +6; TV2-a gets
  the rest (33 tokens binding).

**Acceptance behaviour** (each item maps to a test and names the defect it catches; default
`Settings()`, that is the lexical profile, unless an item says otherwise):

*Earlier messages (lane A)*

1. **Recall across sessions.** The owner says "the gizmo plan for topic3 is due Friday" in session
   A. Then `/new` and four unrelated exchanges. Then "what was the gizmo plan?". The pack's
   `earlier` section quotes the first message with its Brussels date, and the stored reply's
   `cited_json` holds its `event:` ref. *Catches: the lane not wired in the lexical profile; recall
   limited to the recent window.*
2. **Terminal and Telegram.** The same recall works for an earlier turn stored from the terminal
   chat (`CLI_CHAT_ID`) and for one stored from Telegram, read from either transport. *Catches: a
   lane keyed to one chat's resource.*
3. **No duplicate, no self-match.** A matching exchange that `recent` renders shows once, in
   `recent`. The current message never appears in `earlier`, both for a fresh delivery and for a
   redelivered duplicate (same transport message ID). *Catches: a missing `exclude` or
   `before_seq`.*
4. **Cut from `recent`, still recalled.** Three recent exchanges are long enough that `recent`
   renders only the newest two, and the oldest matches the message. It appears in `earlier`.
   *Catches: excluding every exchange `_recent` returned instead of the ones rendered.*
5. **Limit, clip, floor.** Five matching earlier messages of 1,000 characters each:
   - at most two are shown, each at most 200 characters, rendered oldest first;
   - the `earlier` section is at most 300 tokens by the meter;
   - the rest are counted as `at least N more`;
   - a candidate sharing one word with a two-term query is not shown.

   *Catches: an unbounded lane; noise recall; an overclaimed count.*
6. **Accents.** "reuniao amanha" recalls an earlier "reunião amanhã", and the other way round.
   Both pass the overlap floor. *Catches: a floor built on `_words` alone, which casefolds without
   folding marks.*
7. **Owner text only, owner-scoped.** A contact's WhatsApp message, and the owner's own WhatsApp
   message, with the same words, are only counted in `Messages:` and never appear in `earlier`.
   Another owner's matching turn never appears. *Catches: the lane reading source events; a
   cross-owner leak.*
8. **No taint, no aliases, quoted.** Building with a recalled exchange leaves `state.tainted`
   false. `state.aliases` and `state.earlier` equal those of a build without it. An earlier message
   holding `<|im_start|>` or `</data-` reaches the pack stripped and quoted. Under minimal replies,
   that turn sends the minimal pointer. *Catches: tainting every turn (F7 made worse); a stale alias
   that resolves; a fence escape; personal text on a shared screen.*
9. **Dropped for room.** When the allocator drops `earlier`, the stored reply cites no `event:` ref
   of its exchanges, and no alias was adopted. *Catches: refs or aliases of a section the model never
   saw.*
10. **Earlier lane coverage is typed.**
    - "what when who" and "e o é" give `not searched (no searchable words ...)`;
    - `related` patched to raise `sqlite3.OperationalError` gives `could not check right now`, and
      the pack still builds;
    - no match gives `none matched`.

    *Catches: a silent absence the model reads as "you never told me".*
11. **Retracted owner message.** An earlier owner message whose event is retracted is not recalled,
    and a reply that cited it is `[erased]`. *Catches: a missing liveness check; the 025 retraction
    path (`:102`) left untested.*

*What John kept from chats (lane B)*

12. **Count line.** Synthetic digest lines seeded through `write_digest_items` and matching the
    message give the `chats` line with kinds. No line's text, `with_whom` or `when` appears anywhere
    in the pack, the turn is not tainted, and no `note:` ref is supplied. *Catches: third-party text
    in the pack (AD-31 section 4); replies made erasable by lines they never showed.*
13. **Pressure keeps `work`.** A pack within 50 tokens of its budget, with one waiting proposal in
    `work`, keeps `work`. The `chats` line goes first, then `earlier`, and the omitted marker names
    them. *Catches: a recall line displacing the owner's pending work.*
14. **`search(chats)` taints and cites.**
    - Matching lines come back quoted in the data fence, with `note:` and `event:` refs supplied,
      and `tainted_direct` is true.
    - In the same turn, a `memory` change and a `task_create` are held for a tap
      (`needs_confirmation`), today's AD-30 / D4.20 rule.

    *Catches: untainted third-party text; a reply that cannot be erased.*
15. **Disconnected and paused sources.** A line whose every source sits on a disconnected
    connection, and one whose every source sits on a paused connection, are neither counted nor
    returned. *Catches: a leak from a source the owner switched off.*
16. **Another owner.** Another owner's digest lines never appear in the count line or in
    `search(chats)`. *Catches: a cross-owner leak in the new reader.*
17. **Owner-backed versus chat lines.** A `from_owner=1` line and a `from_owner=0` line both taint.
    The rows read `cites an owner message` and `from a chat`, following the stored flag, not
    anything the model wrote. *Catches: treating an owner-backed digest line as an owner statement.*
18. **Control tokens in digest fields.** `<|im_start|>`, `<tool_call>` and a `</data-` fence tag in
    a line's text, `when` and `with_whom` reach the model stripped and quoted. *Catches: a fence
    escape through a digest field.*
19. **More than the scan limit.** With more eligible lines than `scan_limit` (a small limit
    injected in the test), the count line and the tool head say `(not complete)` and never `search
    complete`. *Catches: an overclaim when the reader stopped early.*
20. **After the raw text is gone.** A window is digested and its bodies dropped past the grace
    period by `drop_processed_bodies`, built like
    `test_body_retention.py::test_a_processed_chat_is_dropped_after_the_grace_and_only_the_information_stays`.
    `search(messages)` then honestly finds nothing, while the count line and `search(chats)` still
    find the digest line. *Catches: the digest lane not reaching what retention keeps, the core of
    F27.*
21. **Digest touch.**
    - With edits on, `search(chats)` updates `last_used_at` of the shown lines only. With edits off
      it writes nothing. A failing touch does not fail the tool.
    - The per-chat eviction then evicts an unshown line before a shown one, where it evicted the
      oldest-written before.

    *Catches: digest least-recently-used eviction that is really oldest-written.*
22. **Hybrid profile.** With `retrieval_profile = hybrid` and a fake embedder:
    - the count line and `search(chats)` work as in the lexical profile;
    - the hybrid branch's own `except` (`message_search` patched to raise) gives the failed
      `Messages:` line, not `none matched`.

    *Catches: the new lanes tied to the lexical profile; F25 left in the hybrid branch.*

*Honest results (F25)*

23. **Pack.** The retriever's `search` raising `sqlite3.OperationalError` on every attempt gives a
    `Messages:` line naming `source_unavailable`. A `PaError(STALE_REVISION)` gives
    `stale_revision`. Neither line contains `none matched`. *Catches: F25's failed search reported
    as complete.*
24. **Tool.** Under the same faults `search(messages)` returns `error: source_unavailable - ...` or
    `error: stale_revision - ...`, never `0 results (search complete, nothing found)`. The third
    identical error blocks the tool. *Catches: an empty success from a tool.*
25. **No searchable words.** A query made only of one- and two-character words, punctuation or
    emoji gives `Messages: not searched (...)` in the pack, and `error: invalid_input - ...` from
    `search(messages)` and `search(chats)`. A query of three-letter-or-longer stop words still
    searches the message lane, as before (the D4.13 rule). *Catches: F25's stop-word case, and a
    change to the shared tokeniser.*
26. **Partial, incomplete and stale.**
    - The first attempt raises and the second finds hits: the count is reported as not complete.
    - The retriever reports `IndexStatus.INCOMPLETE`, and separately `IndexStatus.STALE`: the line
      says `the index is not complete` (today it says complete).

    *Catches: an overclaim of completeness.*

*Erasure*

27. **`/forget chat`.** Turn N recalled earlier message M, so N's reply cites `event:M`. Then
    `/forget chat confirm`. After it:
    - the owner has no `conversation_turns` rows;
    - `conversation_turns_fts MATCH` on M's words returns no row;
    - the next turn's `earlier` section says `none matched`.

    *Catches: a lane that caches, or reads a copy that outlives the forget.*
28. **One owner message.** `erase_event_body` on M alone: M is no longer recalled, the reply that
    cited M is `[erased]`, and a reply that did not cite M is unchanged. *Catches: a reply that keeps
    erased words, and an erasure wider than its identity (lessons: erase by identity).*
29. **Digest eviction.** Reply R showed line L through `search(chats)`. Then
    `evict_digest_lines([L])`. R is `[erased]`, L is neither counted nor returned on the next turn,
    and a reply R2 that showed only L2 is untouched. *Catches: a reply that keeps evicted text; a
    blanking wider than the evicted line.*
30. **Forget this chat, shared lines, retraction.**
    - `erase_chat` for chat A removes every line resting on chat A, including a line that rests on
      both A and B, and the replies that cited those lines are `[erased]`.
    - A line resting only on chat B is still recalled.
    - A retraction of a source event removes its line and blanks the reply.

    *Catches: an assumed per-chat precision that trigger 030 does not have; the retraction path
    (030 `:108`) left untested.*

*Budget and time*

31. **Budget overflow degrades.** A rich store fills the pack: full notes, a 14-event agenda, ten
    tasks, three long recent exchanges, two long earlier matches and matching digest lines.
    - `chats` and then `earlier` are dropped first, and the marker says so.
    - Every other section that the same store's pack showed without MEM-1 is still present, byte
      for byte. `pack.tokens` ≤ `PACK_BUDGET`.

    *Catches: the new lanes displacing notes, agenda or recent chat; a pack over its budget.*
32. **Budget pins and request guard.**
    - `PACK_BUDGET` is unchanged. `test_the_budgets_leave_a_thousand_tokens_for_tool_results` and
      `test_with_the_skill_read_and_the_full_pack_the_request_still_has_room` pass with the new
      schema, core schemas are at most 1,967, and the report quotes the measured numbers.
    - Wiring check only, not a budget measurement: with the largest pack, a 2,000-character message
      and a 600-token `search(chats)` result, a request over 6,144 is refused `budget_exhausted`
      before the model sees it (the `FunctionModel` records no request at that size). It proves the
      existing guard still sits in front of the new lanes.

    *Catches: a schema growth past the split; Ollama's silent truncation.*
33. **DST dates.** Earlier messages stored at 2026-10-24T22:30Z, 2026-10-25T00:30Z,
    2026-10-25T01:30Z and 2026-10-25T23:30Z (Brussels 00:30 CEST, 02:30 CEST, 02:30 CET and 00:30
    CET the next day) are labelled `2026-10-25 Sun`, `2026-10-25 Sun`, `2026-10-25 Sun` and
    `2026-10-26 Mon`, and keep their seq order. *Catches: UTC dates, and a fixed +01:00 or +02:00
    offset.*

*Limits, edits, wiring*

34. **Excluded chat, pinned limitation (D5).** After `set_chat_excluded` (`src/pa/ops/sources.py:453`)
    for a chat, without `--forget`, its existing digest lines are still counted and returned by `search(chats)`. The
    test's docstring names D5, so the follow-up changes it on purpose. *Catches: the limitation
    changing silently in either direction.*
35. **Edited messages.**
    - An owner turn redelivered with different text under the same transport message ID is refused
      by the log (`conversation.py:356-361`), and `earlier` shows the stored text once.
    - An edited WhatsApp message (two retained revisions, the newer one the head) never appears in
      `earlier`.
    - MEM-1 does not change what `search(messages)` returns for that message. The test records
      today's result (both revisions) with a comment naming F26, so MEM-2 changes it on purpose.

    *Catches: a lane that reads source revisions; a duplicate from a redelivery.*
36. **Scope marker.** `chats` is added to the scope loop of
    `test_chat_honest.py::test_every_search_result_starts_with_the_local_scope_marker` (`:155`), and
    its result starts with `LOCAL_SCOPE_LINE`. *Catches: a new scope without the "not the web"
    marker.*
37. **Production wiring.** In the shape of `tests/integration/test_chat_compose.py`,
    `_runtime_parts` with default settings, then `parts.ask(store)`, gives chat parts whose
    `context` builds a pack with the `earlier` and `chats` sections, and whose `ChatEnv` serves
    `search(chats)`. *Catches: "built, then not wired" (deep review section 5.3).*

**Check commands:**

```powershell
uv run ruff check . ; uv run ruff format --check . ; uv run pyright ; uv run pyright --pythonplatform Windows
uv run pytest tests/unit tests/policy tests/contract -q
uv run pytest tests/integration -q -k "memory_recall or chat_context or chat_agent or chat_honest or chat_provenance or chat_edits or chat_compose or conversation_log or owner_notes or body_retention or digest or john_ask or telegram_memory_command or memory_view or excluded_chat"
uv run pytest tests/unit/test_chat_budgets.py tests/unit/test_digest.py tests/unit/test_traceability.py -q
uv run pytest tests/integration -q   # once, before reporting: shared chat pack and search (D4.13 lesson)
```

Gate on exit codes, never on piped output (lessons).

**Evidence required:**

- Test names per item, the real command output tails with exit codes, and the list of files changed.
- Measured with the meter, numbers only:
  - core schema tokens before and after (expected 1,961 and 1,967);
  - the room left with each shipped skill read (expected 767 and 747);
  - the largest `earlier` section on the worst-case store of item 5;
  - `pack.tokens` and `dropped` on the rich store of item 31.
- The excluded-chat limitation, stated in the report: after `john sources exclude <chat>` without
  `--forget`, existing digest lines stay countable and searchable (item 34, D5 follow-up).
- Whether the `search` schema changed (it does, by one scope) and which pack lines changed. The
  integration owner then runs `tests/local/test_chat_local.py` three times on the laptop before the
  merge (lessons, 8 Nov). The slice never runs it.

**Existing tests to change on purpose, not loosen:**

- `test_chat_honest.py:155`: `chats` is added to the scope loop (item 36).
- No other change is expected. The pins checked are `test_chat_context.py:136`
  (`Messages: 1 may match this message`, still true), the schema-range and skill-room tests in
  `tests/unit/test_chat_budgets.py`, and the failure-marker test at `test_chat_honest.py:164-171`.

If any other test must change, list it in the report as a deliberate change.

**Accepted limits (Evidence):**

- Pasted third-party text inside an owner turn is recallable, untainted, across sessions (security
  M2), though it is quoted through `untrusted()` inside the data fence.
- The message lane and the earlier lane use different stop-word lists (`pa.memory.stopwords` and
  `conversation._STOPWORDS`).
- After retention, `search(messages)` reports `(index incomplete)` for old chats.
- The `cites an owner message` label says only that the digest model cited an owner message; it
  is not the owner's own statement.

**Out of scope / follow-ups:**

- `OwnerNotes.update` should refuse a digest row for a non-digest source (security L2); outside this
  slice's paths.
- F26 (only the current revision in search) stays for MEM-2.

- **`search(history)`** (D6), deferred for the schema budget. It must close the `before_seq` gap:
  `ToolDeps` carries the message's event (`message_event`), not the turn's seq. So the follow-up
  must pass the current turn's seq to `related` (`before_seq`), and not merely drop the current
  message by event ID. Otherwise a turn stored later (a terminal turn beside a Telegram turn) could
  be returned. It also needs its own schema room.
- **MEM-2 (F26):** only the current revision in search, as sketched in design 8.
- **D5:** excluded chats in recall. It needs the `ChatExclusions` reader passed through `app.py` as
  a chat-gate seam.
- The rest of F28: nothing writes owner-stated notes for the travel preparation; the 3,575-character
  caps against the 480-token share; notes that do not fit are reachable by no tool.
- F23 and F24: eviction blanks replies. MEM-1 makes digest lines citable, so a routine per-chat
  eviction blanks the replies that read the evicted line. The touch on read lowers how often. The
  F23 fix will apply to notes and digest lines alike.
- F13: a pack budget that knows the message's length. MEM-1 leaves the pack's worst case where it is.
- F29: control tokens in hybrid results. The new lanes quote through `untrusted()`.
- Typed-memory recall and `search(memory)` in the lexical profile; neighbouring messages in the
  lexical profile; the migration 026 time range (D4).
- A failure that `AskRetrieval._search` swallows in the hybrid profile; it reports an incomplete
  index today.
- One stop-word set instead of two (`conversation._STOPWORDS` and `memory/stopwords.py`). Merging
  them changes what `related` finds.
- Showing recall in the dashboard's memory panel (teacher proposals section 1.2, panel 6). MEM-1 makes
  stored memory used; showing it is the dashboard work.
- F7: taint is too blunt for tasks.

## Implementer report

- Slice / branch / base → head commit: MEM-1 / `slice/mem1-memory-recall` / base `4d35f71`
  (`integration/teacher-improvements`); head is the commit that carries this report.
- Files changed:
  - `src/pa/agents/chat_context.py`: `MessageHits` and `failure_category`, typed
    `lexical_messages`, honest `Messages:` lines, `_recent_section` returns the rendered owner seqs,
    new `_earlier_section` and `_chats_section` (last in the draft list), `SHARES["earlier"] = 300`
    and `SHARES["chats"] = 60`, a `digest_scan_limit` constructor option, docstring and `__all__`.
  - `src/pa/agents/chat_tools.py`: `search` gains the `chats` scope (`_search_chats`,
    `_chat_note_row`), typed failures in the lexical `messages` branch, `(index incomplete)` on any
    partial result, touch of shown digest lines.
  - `src/pa/memory/conversation.py`: `recall_terms` (and `related` uses it).
  - `src/pa/memory/digest.py`: `matching_digest_items`, `DigestMatch`, corrected module docstring.
  - `docs/delivery/traceability.toml`: the MEM-1 entry only (`fixture_done`, code, tests).
  - Tests: new `tests/integration/test_memory_recall.py`, `test_memory_recall_erasure.py`,
    `test_memory_recall_wiring.py`; appended to `test_chat_context.py` (item 33),
    `test_conversation_log.py`, `tests/unit/test_chat_budgets.py`, `tests/unit/test_digest.py`;
    `test_chat_honest.py` scope loop gains `chats`; helpers appended to `chat_support.py`.
- Contracts consumed / changes requested: none changed. No core, schema, migration, `uv.lock`,
  policy, `app.py`, `chat.py`, `john.agent.md` or frozen-retrieval edit.
- Commands run (real output tails):
  - `uv run ruff check .` exit 0 (All checks passed); `uv run ruff format --check .` exit 0
    (1021 files already formatted).
  - `uv run pyright` and `uv run pyright --pythonplatform Windows`: 0 errors, exit 0 (the Linux run
    found four typing errors in my new tests; fixed and re-checked on the touched files with 0
    errors).
  - `uv run pytest tests/unit tests/policy tests/contract -q`: `7893 passed, 152 skipped` exit 0
    (the run started before the typing-only test fixes; the touched tests were re-run green).
  - Integration `-k` set (brief list plus `chat or memory or digest or conversation or notes or
    erasure or forget`): `1208 passed, 2 skipped, 4456 deselected in 1144.09s` exit 0 (the skips
    are a symlink and a POSIX case). The full `tests/integration` run was not done here.
  - Before my changes landed in tests, the same `-k` set on the changed source passed:
    `922 passed, 4683 deselected` exit 0.
- Measured (project meter, `tests/unit/test_chat_budgets.py` helpers):
  - core tool schemas 1,961 → **1,967** (+6); template 600 (unedited); left for message and
    tool results 1,333 → 1,327 (floor 1,000);
  - skill-read room: flight-search 774 → **767**, web-search 753 → **747** (floor 700);
  - largest `earlier` section on the item 5 worst-case store (five 1,000-character matches):
    **197** tokens (share 300); `chats` line with two kinds: **41** tokens (share 60);
  - item 31 rich store: `pack.tokens` 2,082, `dropped = ("chats", "earlier")`, every other
    section byte-identical to the unconstrained build.
  - `search` schema changed by one scope (`chats`); pack lines changed: `Messages:` honest
    variants, plus the new `Earlier messages to John` and `What John kept from chats` sections.
    The integration owner still runs `tests/local/test_chat_local.py` three times.
- Acceptance evidence (item → test, all in `tests/integration/` unless noted):
  1 `test_item_1_...recalled_after_new`; 2 `test_item_2_...terminal_turn_and_a_telegram_turn`;
  3 `test_item_3_...shown_twice` and `..._never_matches_itself_not_even_when_it_is_delivered_again`;
  4 `test_item_4_...recent_share_cut`; 5 `test_item_5_the_lane_is_bounded...` and
  `..._shares_one_word...`; 6 `test_item_6_accents...`; 7 `test_item_7_only_owner_text...`;
  8 `test_item_8_...taints_nothing`; 9 `test_item_9_a_dropped_earlier_section...`;
  10 `test_item_10_the_earlier_coverage_line_is_typed`; 11 `test_item_11_a_retracted_owner_message...`;
  12 `test_item_12_the_count_line...`; 13 `test_item_13_pressure_drops_chats_then_earlier...`;
  14 `test_item_14_search_chats_quotes_taints_and_cites`; 15 `test_item_15_a_paused_or_disconnected...`;
  16 `test_item_16_another_owners_digest_lines...`; 17 `test_item_17_...follow_the_stored_flag`;
  18 `test_item_18_control_tokens_in_every_digest_field...`; 19 `test_item_19_more_lines_than_the_scan_limit...`;
  20 `test_memory_recall_erasure.py::test_item_20_...`; 21 `test_item_21_search_touches...`,
  `..._a_failing_touch...`, `..._the_per_chat_eviction...`; 22 `test_item_22_the_hybrid_profile...`;
  23 `test_item_23_...`; 24 `test_item_24_...`; 25 `test_item_25_...` (two tests);
  26 `test_item_26_...` (three tests); 27-30 `test_memory_recall_erasure.py::test_item_27..30`;
  31 `test_item_31_a_rich_store...`; 32 `tests/unit/test_chat_budgets.py` (three new tests plus the two
  existing room tests) and `test_item_32_the_request_guard...`; 33 `test_chat_context.py::
  test_an_earlier_message_is_dated_in_brussels...` and `..._keep_their_order...`; 34 `test_item_34_...`;
  35 `test_item_35_...` (two tests); 36 `test_chat_honest.py::
  test_every_search_result_starts_with_the_local_scope_marker` (loop now has `chats`);
  37 `test_memory_recall_wiring.py`.
  Without the source change the new test files fail at collection (missing `matching_digest_items`,
  `recall_terms`, `EARLIER_TEXT_CHARS`); checked by stashing `src`.
- Failure cases covered / not covered: all named in the brief are covered (duplicate and redelivered
  turn, retraction, `/forget chat`, one-message erasure, digest eviction, shared lines, DST on
  25 Oct, wrong owner, paused and revoked sources, injected control tokens, index faults, partial,
  incomplete and stale index, scan limit). Not covered: a real model run (forbidden here).
- Limitations, assumptions, open questions:
  - Item 14 wording: in a tainted turn `task_create` is held for a tap (`needs_confirmation`), as
    today's code does (`test_chat_edits.py`); it is not refused `permission_denied`. The test pins the
    held behaviour, as the brief's "refused" differs from the code.
  - Item 20: after the raw text is dropped `search(messages)` returns 0 results with
    `(index incomplete)` (honest), not `search complete, nothing found`.
  - Item 35: both revisions of an edited WhatsApp message are still returned by `search(messages)`
    (F26, recorded for MEM-2).
  - Item 32 is a wiring check: the 2,000-character message is refused before the model sees it.
  - D5 stands: after `john sources exclude <chat>` without `--forget`, existing digest lines stay
    countable and searchable (item 34).
  - A partial or incomplete message search now says `(index incomplete)` in the `search` head even
    when items were found (was only on an empty result); no existing test pinned the old head.
  - The `lexical` index status is now reported honestly, so a pack can say `the index is not complete`
    where it used to say `(complete)` (item 26).

### Review fixes

Security M1: the earlier lane skips an owner turn whose reply plan records a memory write, so a
forgotten note's source message cannot return in a later session. The durable signal is the reply's
stored `plan_json`, read by structure only (`memory_was_written`): `forgot` set, the `memory` tool in
`tool_trace`, or `owner_facts` with `saved` or `updated` above zero or still `attempting`. Residual:
a message the background pass has not read yet (no `owner_facts` mark) is still recallable until it
has. Security L1: the digest row label is now `cites an owner message`. Brief corrections: item 14
wording, accepted limits and follow-ups above.

Round 2: `memory_was_written` now fails closed. Every owner-facts outcome counts as touched unless it
is provably a no-op (a `skipped` mark, or a `done` or `failed` mark with `saved`, `updated`,
`evicted` and `skipped` all zero and no `reason` on `done`); an unknown state or a malformed count is
touched. `tool_trace` is capped at `MAX_TRACE` (24), so `TurnState.memory_touched` (set in `trace()`
for any `memory` call) is stored as `memory_written` in the plan and read first; the trace stays a
fallback. Owner chat turns (`owner_command:` events) are excluded from the lexical scope
(`pa.memory.retrieval._scope`) and from the chunk index, pinned by two tests, so `search(messages)`
and the typed-memory index cannot reach them. Open window: a reply with no `owner_facts` mark yet
(the pass has not read it) is not treated as touched.

## Review

- Verdict: approve · changes required · blocked
- Findings (severity, file:line, failure scenario, fix):
- Verified vs assumed:

## Integration (orchestrator)

- Merged as commit:
- Checks on the integrated commit (incl. `-m local_model` if the slice touches model calls):
- Ledger updated (`docs/delivery/status.md`): human minutes, AI elapsed, GPU time, provider waits

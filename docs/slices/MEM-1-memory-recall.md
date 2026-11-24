# Slice MEM-1 — John remembers what was said

## Brief

| Field | Value |
|---|---|
| Package / tasks | Teacher notes "the project is too simple" and "show the stored memory". Deep review 18 Nov ([deep-review-2026-11-18.md](../delivery/deep-review-2026-11-18.md)) section 4.4: F27 (memory lanes off in the default profile), F25 (a failed or empty search reported as "none matched (complete)"), and the digest part of F28 (least recently used). F26 is placed below as a follow-up. Rules: [AD-30](../decisions/AD-30-john-ai-chat-agent.md) sections 4 and 11.1, [AD-31](../decisions/AD-31-whatsapp-process-then-forget.md) section 4. Builds on D4.11 (conversation log), D3.21 (chat digest) and D4.19a (note touch) |
| Human owner / reviewer | Rodrigo; three-layer review (blind, edge, acceptance) plus security review (retrieval, taint, erasure, prompt) |
| Base commit | `57eaa2e` (`integration/teacher-improvements`) when briefed. The effective base is recorded at start (see the start condition) |
| Branch | `slice/mem1-memory-recall` |
| Mode | fixture only. Synthetic data in temporary databases; offline `FunctionModel` / `TestModel`; no live account, no model call, no GPU |

**Start condition.** MEM-1 shares one file with slices that are running or queued on this branch:
`src/pa/agents/chat_tools.py`. DR1a edits `_decide` and `_held_task` there; TV2-a edits the
`task_update` actions and may move `_resolve_owner_words`. MEM-1 edits only the `search` function,
its scope literal, the `lexical_messages` call and imports in that file.

- It starts once DR1a is merged into `integration/teacher-improvements`. The orchestrator cuts this
  branch from that tip and records it here as the effective base.
- It may run beside TV2-a and TV2-b. Checked against the TV2-a and TV2-b allowed paths and against
  the diffs of `slice/dr1a-ledger-integrity`, `slice/dr1b-delivery-reliability` and
  `slice/dr1c-update-safety`: no other path is shared. DR1b (`channel/inbound.py`,
  `channel/commands.py`, `ops/runtime.py`, ...) and DR1c (`db/connection.py`, `db/store.py`,
  `cli/lifecycle.py`, ...) need not be merged first.
- Whichever of TV2-a and MEM-1 merges second rebases onto the integrated tip before its review,
  re-runs the chat tests and re-measures the tool schemas (decision D7).
- The AD-36 app slices on `integration/john-app` edit `src/pa/app.py`. MEM-1 does not touch it.

Line numbers below are from `57eaa2e` and will move.

**Traceability.** The orchestrator adds a `MEM-1` entry (status `not_started`) to
`docs/delivery/traceability.toml` when it integrates this brief. The slice edits only that entry.

**How to read [decision].** Each owner choice is marked **[decision]** with a recommendation. The
slice implements the recommendation unless the integration owner records another choice in this
brief before the slice starts.

**Why (verified on `57eaa2e`; the review's line numbers were on `38e2b94`):**

- **The default profile.** `Settings.retrieval_profile` defaults to `lexical`
  (`src/pa/ops/config.py:256-262`). The chat wiring builds `AskRetrieval` only when the hybrid
  index exists (`src/pa/app.py:927-937`). The default pack gets `retrieval=None` and the lexical
  `EvidenceRetriever` (`:961-969`). So there is no typed-memory recall, `search(memory)` is refused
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

**Goal (one sentence):** in the default `lexical` profile, the chat pack recalls the owner's own
earlier messages that match the new one and counts what John kept from chats that matches it, the
`search` tool reads both, and every search that fails or has nothing to search says so with a typed
category. All of it fits the existing pack budget and disappears exactly when its source is erased,
forgotten or evicted.

**Allowed paths:**

- `src/pa/agents/chat_context.py`:
  - `lexical_messages` returns a typed outcome (design 4);
  - `_retrieval_section` and `_message_hits`: the honest lines, and the digest count line;
  - a new `_earlier_section`, its constants and its `SHARES["earlier"]` entry;
  - `build`: the earlier draft appended last;
  - the module docstring's section list, and `__all__`.
- `src/pa/agents/chat_tools.py`: `search` only, meaning the `history` and `chats` scopes, the typed
  failures of the lexical branch and the touch of shown digest lines. Also the `lexical_messages`
  call site and imports. The tool's description at `:1687` stays as it is.
- `src/pa/memory/conversation.py`: one public helper, `recall_terms(text)`, that exposes the log's
  own term builder (`_words`, de-duplicated, in order), so a caller can tell "no searchable words"
  from "nothing matched". `related` and the stop-word set stay unchanged.
- `src/pa/memory/digest.py`: one new reader, `matching_digest_items` (design 3). `digest_items`,
  `write_digest_items`, the line format and eviction stay unchanged.
- `docs/delivery/traceability.toml`: the `MEM-1` entry only.
- Tests:
  - new `tests/integration/test_memory_recall.py`, `tests/integration/test_memory_recall_erasure.py`
    and `tests/integration/test_memory_recall_wiring.py`;
  - appended to `tests/integration/test_chat_context.py`, `tests/integration/test_conversation_log.py`,
    `tests/unit/test_chat_budgets.py` and `tests/unit/test_digest.py`;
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
- `question_terms` (`pa.agents.ask_reference`) and `content_words` (`pa.memory.stopwords`), used,
  not changed.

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
  The recommended design needs no new setting and no new wiring: `ChatContextReader` already holds
  the store and the conversation log, and `ChatEnv` already holds the store and the notes.
- `src/pa/memory/notes.py`, `src/pa/ingest/digest.py`, `src/pa/db/retention.py` (DR1a) and
  `src/pa/ops/memory_view.py`.
- Every DR1a, DR1b, DR1c, TV2-a and TV2-b path except the agreed `search` hunk of `chat_tools.py`.
- Changing `PACK_BUDGET`, `SCHEMA_BUDGET`, `MIN_TOOL_RESULT_ROOM`, `MAX_RESULT_TOKENS`, an existing
  share or the allocator's drop rule.
- A model call. A new regex, keyword, stop-word or phrase list over the owner's or the model's words:
  the lanes use the existing term builders (`conversation._words` through `recall_terms`, and
  `question_terms`). `chat_context.py` and `chat_tools.py` stay inside
  `tests/policy/test_chat_boundaries.py` (no `re`, no literal word lists).
- Rendering digest free text in the pack. Giving a digest line or an earlier message an alias.
- Live calls and GPU runs.

**Orchestrator contract (before the slice):** none under the recommended decisions. No core type,
migration, `uv.lock` or action-policy change is needed. A contract change would be needed only if
the integration owner picks an alternative:

- D2's alternative as written (showing John's earlier reply and supplying that reply's own
  references) needs none. Only a variant with a reply-to-reply reference (a `turn:` cited kind)
  would need a migration, with a trigger that blanks a reply when a reply it showed is blanked. The
  `CITED_KINDS` sets in `conversation.py:67` and `chat_state.py:42` are not core, but the trigger is
  schema.
- A full-text index over digest lines, if the scan bound in design 3 proves too small, needs a
  migration. It is not needed at the 120,000-character cap.
- F26 (follow-up) needs no migration, since `source_heads` exists, but it edits a frozen retrieval
  source.

The orchestrator's only step before the slice is the traceability entry above.

**Design, fixed:**

1. **Lane A: earlier messages to John (the `earlier` section).**
   - `_earlier_section(ctx, query, recent, before_seq)`, where `query` is the cleaned message the
     retrieval section already uses (`clean_text(strip_special(message), MAX_QUERY_CHARS)`).
   - Terms: `recall_terms(query)[:MAX_SEARCH_TERMS]`. No terms gives the coverage line
     `Earlier messages to John: not searched (no searchable words in this message).`
   - Candidates: `log.related(ctx, query, MAX_RELATED, exclude=<owner seqs of the recent exchanges>,
     before_seq=before_seq)`. Every session counts, including turns from before `/new` (D4.11:
     "a past session stays retrievable"). The current message is never its own match: both
     transports store the turn first and pass its seq (`src/pa/ops/ask_compose.py:146-147`).
   - Relevance floor: a candidate is kept when its own `recall_terms` share at least
     `min(2, len(terms))` words with the query terms. This is the precedent of `ask_reference`
     ("share at least two of the question's content words, one when the question has one"). It
     counts overlap and judges no wording.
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
     while they fit; the rest are counted (`N more match; read them with search (history)`). Other
     coverage lines: `none matched this message` and `could not check right now` (a `PaError` or
     `sqlite3.Error` from the log). The pack still builds after a failure.
   - Refs: each shown exchange supplies `event:<owner turn event_id>`, so the stored reply cites it.
     Nothing is adopted: no alias, no `earlier` entry, no reply plan is read.
   - Trust: owner-authored text (AD-30 11.1). It never taints and is marked `personal`, so minimal
     replies apply.
   - Order: the `earlier` draft is the last in `build`'s list (`chat_context.py:421-432`), so the
     allocator drops it first.
2. **`search(history)`** (D6) reads the same lane deeper.
   - `q` gives terms through `recall_terms`. No terms is `invalid_input` ("the query has no
     searchable words").
   - It calls `related(ctx, q, MAX_SEARCH_ITEMS + 1)` and drops the turn whose `event_id` is the
     current message's (`ToolDeps.message_event`). It applies the same relevance floor and liveness
     check.
   - Rows are `history | <Brussels date> <weekday> | owner: <untrusted(text, 280)>`, each with the
     ref `event:<id>`, clipped by `clip_shown`.
   - No taint. The `LOCAL_SCOPE_LINE` marker applies as for every local scope.
3. **Lane B: what John kept from chats (the digest).**
   - **The reader.** `matching_digest_items(store, ctx, terms, *, connection_ids, limit,
     scan_limit=2_000) -> DigestMatch`, in `memory/digest.py`.
     - `require_digest_writer(ctx)`. Empty `terms` is `invalid_input`.
     - One reader query takes the owner's `info`/`chat_digest` lines, newest first, up to
       `scan_limit + 1`. A line is eligible only when at least one source event is retained, not
       retracted, and sits on one of `connection_ids`. That is the rule of
       `MemoryIndex._in_scope`, so a disconnected or paused source's lines are neither counted nor
       shown, as its messages are not.
     - Match: the line's text, `with_whom` and `when` are split into letter-or-digit runs of 3 to
       40 characters with a character-class loop (no pattern, like `ask_reference._words`) and
       folded with `pa.memory.stopwords.fold`. A line matches when it shares at least
       `min(2, len(terms))` words with `terms`. Rank: shared count, then newest.
     - `DigestMatch` holds the entries (at most `limit`, with their sources as `digest_items`
       builds them), `matched` (the total), `kinds` (a count per `DigestKind`) and `complete`
       (False when more than `scan_limit` eligible lines exist).
     - No text is logged.
   - **The pack.** One count line in the retrieval section, built from the owner's message
     through `question_terms`, the same terms as the message lane:
     - `What John kept from chats: N may match (person 1, plan 2); read them with search (chats).`
       Kinds are a closed set, so code may render them (AD-31 section 4);
     - otherwise `none kept`, `none matched`, `not searched (no searchable words in this message)`
       or `could not check right now`, with `(not complete)` when `complete` is False;
     - no digest text and no `with_whom`. No ref is supplied, as the `Messages:` count line supplies
       none. The pack is not tainted.
     - The line only exists when the retrieval section reaches its search, that is, when a message
       source is connected (`chat_context.py:812-815`).
   - **The tool.** `search(chats)`:
     - terms from `question_terms(q)`; none is `invalid_input`; a store error is
       `source_unavailable`;
     - rows `chat note | <kind>[ (<relation>)] | <untrusted(text, 160)>[ | when:
       <untrusted(when, 60)>][ | with: <untrusted(with_whom, 60)>] | <the owner wrote it or from a
       chat> | kept <Brussels date>`. The owner-or-chat label comes from the code-computed
       `from_owner`, never from the model;
     - each row's refs are `note:<id>` plus up to four `event:<source>`, the `memory_item`
       precedent (`ask_memory.py:92-117`), so erasing any of them erases the reply;
     - any returned row taints the turn: `state.taint("search (chats) returned text read from
       other people's chats")`, for `from_owner` lines too. Every digest line was written by a
       model that read other people's messages (`memory/digest.py:13-16`);
     - the head is `search chats: N results`, plus `(search complete, nothing found)` only when
       `complete` holds and nothing matched, and `(not complete)` otherwise.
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
     and no selected connection was unavailable. Today it is always True.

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
5. **Budget.** Measured on `57eaa2e` with the project's meter (`pa.agents.tokens.estimate_tokens`,
   scratch script, not committed):

   | Request part | Today | After MEM-1 |
   |---|---|---|
   | Input limit (`CHAT_BUDGET.input_limit`) | 6,144 | 6,144 |
   | Template (`john.agent.md`) | 600 (its cap) | 600 (not edited) |
   | Core tool schemas | 1,961 (ceiling 2,000) | at most 1,977 (`chats` +8, `history` +8) |
   | Pack (`PACK_BUDGET`) | 2,250 | 2,250, unchanged |
   | Left for the message, framing and tool results | 1,333 | at least 1,317 (test floor 1,000) |

   | Section, in draft order | Share | Enforced | MEM-1 |
   |---|---|---|---|
   | chat, dates, sources | 150, 360, 200 | no (fixed lines) | unchanged |
   | notes, agenda, tasks | 480, 420, 300 | yes | unchanged |
   | skills | 160 | no | unchanged |
   | recent | 480 | yes | unchanged |
   | retrieval | 260 | no (bounded lines) | plus one count line, 47 tokens measured |
   | work | 140 | no | unchanged |
   | **earlier** (new, last) | **300** | yes, whole exchanges | header 31 + 2 × 131 (200 Portuguese characters each) = 293 |
   | Sum | 2,950 | | 3,250, against the same 2,250 budget |

   The new lanes add no new budget. They take room inside the pack's existing 2,250 tokens, so the
   request's worst case is the same as today. Two counts precede every model call: the pack's own
   (each section is counted, `chat_context.py:434-445`) and `ChargedChatModel`'s count of the whole
   request, which refuses above 6,144 with `budget_exhausted` (`src/pa/agents/role_tools.py:202-207`).
   That second count is what stops Ollama's silent truncation.

   Degrade path, in order:
   1. inside the lane: whole exchanges while the share holds, the rest counted;
   2. a pack over budget: `earlier` goes first (`[omitted for room: earlier]`), so it can never
      displace a section the pack showed before;
   3. a tool result: clipped to 600 tokens in whole lines;
   4. the instructions (the template) are outside the pack, so no path drops them.
6. **Erasure.** Every lane reads the live tables at build time and keeps no copy. A reply that
   showed recalled text cites its source, so the existing triggers erase it:

   | Recalled | Erasure path | Trigger or code | Recall after | Reply that showed it |
   |---|---|---|---|---|
   | earlier owner message | `/forget chat confirm` (`ConversationCommands.handle`, `channel/commands.py:357-369`) → `OwnerProfile.forget_chat` (`memory/owner_profile.py:462`) → `ConversationLog.forget_all` (`conversation.py:910-939`): `erase_event_body` per message, then every turn deleted | 025 `erase_conversation_turns` (`:67`); FTS row by `conversation_turns_fts_delete` (`:59`); replies cascade | nothing | 025 `erase_cited_replies_on_event_erasure` (`:84`); `forget_all` deletes every turn |
   | earlier owner message | one message erased or retracted | 025 `:67`, `:84`, `:102` | gone | `[erased]`, by its `event:` ref |
   | digest line | per-chat eviction (`_make_room_in_chat` → `evict_digest_lines`), digest-wide eviction (`_make_room` in `OwnerNotes.save`), a source erased or retracted, "forget this chat" (`john sources exclude <chat> --forget` → `erase_chat`, `retention.py:133`) | 030 `erase_owner_notes_on_event_erasure` (`:83`) and `_on_retraction` (`:108`) delete the line; every delete fires 030 `erase_cited_replies_on_note_removal` (`:46`) | not counted, not returned | `[erased]`, by `note:<id>`, and by `event:<source>` through 025 `:84` and `:102` |

   A count line supplies no ref, so evicting a line that was only counted blanks no reply.
7. **Trust.**
   - The earlier lane carries only owner turns of the control chat or the terminal (only `role =
     'owner'` rows are indexed, migration 025). A contact's message, and the owner's own message
     inside a WhatsApp chat, are source events. They stay a count in the `Messages:` line.
   - Recalled owner text is quoted with `untrusted()`, so control tokens and fence tags are
     stripped.
   - Digest text reaches the model only through `search(chats)`, inside the turn's data fence, and
     taints the turn. After that, task and note changes are held for a tap and `task_create` is
     refused (D4.20, AD-30 11.1).
   - No lane reads or writes a time from words. Dates are code-formatted from stored aware UTC
     instants, in Europe/Brussels.
   - With the hosted model on (AD-34), the earlier lane adds the owner's own earlier words to what
     the provider receives. It adds no third-party text to the pack.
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
  each, share 300, across every session, with a relevance floor of `min(2, terms)` shared words.
  Alternative: three of 120 characters.
- **[decision] D4. Time ranges?** Recommendation: none in MEM-1. If wanted later, the shape is
  typed `from_day` and `to_day` (`date`) arguments on `search` for `history` and `chats`:
  - range-checked (1970 to 2200, `from_day` ≤ `to_day`, at most 366 days, the lessons' date rule);
  - turned into aware UTC with `local_day_start` (Europe/Brussels);
  - tested on 25 Oct 2026.

  The message lane would need the sent time, which lives in the frozen `retrieval.py`.
- **[decision] D5. Should recall hide excluded chats?** Recommendation: a follow-up, not here.
  `/memory` already shows those lines, the owner's remedy is `john sources exclude <chat>
  --forget`, and hiding them needs the chat-gate seam wired through `app.py`.
- **[decision] D6. Add `search(history)`?** Recommendation: yes (8 schema tokens), so the earlier
  lane's "more match" line has a way to be read. It is the first thing to drop if D7 leaves too
  little room.
- **[decision] D7, for the orchestrator: how is the schema headroom split?** 39 tokens are left
  (1,961 of 2,000), and TV2-a also grows `task_update`. Recommendation: MEM-1 spends at most 16.
  The slice that merges second re-measures; if the total is over 2,000, it stops and reports.
  Neither slice changes `SCHEMA_BUDGET` or `PACK_BUDGET`: the integration owner chooses between
  shortening descriptions and moving room from the pack.

**Acceptance behaviour** (each item maps to a test and names the defect it catches; default
`Settings()`, that is the lexical profile, unless an item says otherwise):

1. **Recall across sessions.** The owner says "the gizmo plan for topic3 is due Friday" in session
   A. Then `/new` and four unrelated exchanges. Then "what was the gizmo plan?". The pack's
   `earlier` section quotes the first message with its Brussels date, and the stored reply's
   `cited_json` holds its `event:` ref. *Catches: the lane not wired in the lexical profile; recall
   limited to the recent window.*
2. **No duplicate, no self-match.** A matching exchange inside the recent window shows once, in
   `recent`. The current message never appears in `earlier`, both for a fresh delivery and for a
   redelivered duplicate (same transport message ID). *Catches: a missing `exclude` or
   `before_seq`.*
3. **Limit, clip, floor.** Five matching earlier messages of 1,000 characters each:
   - at most two are shown, each at most 200 characters, rendered oldest first;
   - the `earlier` section is at most 300 tokens by the meter, and "more match" is counted;
   - a candidate sharing one word with a two-term query is not shown.
   *Catches: an unbounded lane; noise recall.*
4. **Owner text only, owner-scoped.** A contact's WhatsApp message, and the owner's own WhatsApp
   message, with the same words, are only counted in `Messages:` and never appear in `earlier`.
   Another owner's matching turn never appears. *Catches: the lane reading source events; a
   cross-owner leak.*
5. **No taint, no aliases, quoted.** Building with a recalled exchange leaves `state.tainted`
   false. `state.aliases` and `state.earlier` equal those of a build without it. An earlier message
   holding `<|im_start|>` or `</data-` reaches the pack stripped and quoted. Under minimal replies,
   that turn sends the minimal pointer. *Catches: tainting every turn (F7 made worse); a stale alias
   that resolves; a fence escape; personal text on a shared screen.*
6. **Earlier lane coverage is typed.**
   - "what when who" and "e o é" give `not searched (no searchable words ...)`;
   - `related` patched to raise `sqlite3.OperationalError` gives `could not check right now`, and
     the pack still builds;
   - no match gives `none matched`.
   *Catches: a silent absence the model reads as "you never told me".*
7. **`search(history)`.** It returns up to six owner messages with dates and `event:` refs, never
   the current message, and does not taint. A query with no searchable words gives
   `error: invalid_input - ...`. *Catches: a tail with no way to read it; tainting owner text.*
8. **Digest count line.** Synthetic digest lines seeded through `write_digest_items` and matching
   the message give the count line with kinds. No line's text, `with_whom` or `when` appears
   anywhere in the pack, the turn is not tainted, and no `note:` ref is supplied. *Catches:
   third-party text in the pack (AD-31 section 4); replies made erasable by lines they never
   showed.*
9. **`search(chats)` taints and cites.**
   - Matching lines come back quoted in the data fence, with `note:` and `event:` refs supplied,
     and `tainted_direct` is true.
   - In the same turn, a `memory` save is held for a tap and `task_create` is refused
     `permission_denied`.
   - A line whose every source sits on a disconnected connection is neither counted nor returned.

   *Catches: untainted third-party text; a reply that cannot be erased; a leak from a disconnected
   source.*
10. **Owner versus contact digest lines.** A `from_owner=1` line and a `from_owner=0` line both
    taint, and the row label matches the stored flag, not anything the model wrote. *Catches:
    treating an owner-backed digest line as an owner statement.*
11. **After the raw text is gone.** A window is digested and its bodies dropped past the grace
    period by `drop_processed_bodies`, built like
    `test_body_retention.py::test_a_processed_chat_is_dropped_after_the_grace_and_only_the_information_stays`.
    `search(messages)` then honestly finds nothing, while the pack count and `search(chats)` still
    find the digest line. *Catches: the digest lane not reaching what retention keeps, the core of
    F27.*
12. **Digest touch.**
    - With edits on, `search(chats)` updates `last_used_at` of the shown lines only. With edits off
      it writes nothing. A failing touch does not fail the tool.
    - The per-chat eviction then evicts an unshown line before a shown one, where it evicted the
      oldest-written before.

    *Catches: digest least-recently-used eviction that is really oldest-written.*
13. **F25, pack.** The retriever's `search` raising `sqlite3.OperationalError` on every attempt
    gives a `Messages:` line naming `source_unavailable`. A `PaError(STALE_REVISION)` gives
    `stale_revision`. Neither line contains `none matched`. *Catches: F25's failed search reported as
    complete.*
14. **F25, tool.** Under the same faults `search(messages)` returns `error: source_unavailable - ...`
    or `error: stale_revision - ...`, never `0 results (search complete, nothing found)`. The third
    identical error blocks the tool. *Catches: an empty success from a tool.*
15. **No searchable words.** A query made only of one- and two-character words, punctuation or
    emoji gives `Messages: not searched (...)` in the pack, and `error: invalid_input - ...` from
    `search(messages)` and `search(chats)`. A query of three-letter-or-longer stop words still
    searches the message lane, as before (the D4.13 rule). *Catches: F25's stop-word case, and a
    change to the shared tokeniser.*
16. **Partial and incomplete.**
    - The first attempt raises and the second finds hits: the count is reported as not complete.
    - The retriever reports `IndexStatus.INCOMPLETE`: the line says `the index is not complete`
      (today it says complete).
    - The hybrid branch's own `except` gives the failed line.

    *Catches: an overclaim of completeness.*
17. **Erasure, `/forget chat`.** Turn N recalled earlier message M, so N's reply cites `event:M`.
    Then `/forget chat confirm`. After it:
    - the owner has no `conversation_turns` rows;
    - `conversation_turns_fts MATCH` on M's words returns no row;
    - the next turn's `earlier` section says `none matched`, and `search(history)` finds nothing.

    *Catches: a lane that caches, or reads a copy that outlives the forget.*
18. **Erasure, one owner message.** `erase_event_body` on M alone: M is no longer recalled, the
    reply that cited M is `[erased]`, and a reply that did not cite M is unchanged. *Catches: a reply
    that keeps erased words, and an erasure wider than its identity (lessons: erase by identity).*
19. **Erasure, digest eviction.** Reply R showed line L through `search(chats)`. Then
    `evict_digest_lines([L])`. R is `[erased]`, L is neither counted nor returned on the next turn,
    and a reply R2 that showed only L2 is untouched. *Catches: a reply that keeps evicted text; a
    blanking wider than the evicted line.*
20. **Erasure, forget this chat and retraction.**
    - `erase_chat` for chat A removes the lines resting on chat A, and their replies are `[erased]`.
      A line resting only on chat B is still recalled.
    - A retraction of a source event removes its line and blanks the reply.

    *Catches: per-chat imprecision; the retraction path (030 `:108`) left untested.*
21. **Budget overflow degrades.** A rich store fills the pack: full notes, a 14-event agenda, ten
    tasks, three long recent exchanges and two long earlier matches.
    - `earlier` is dropped first and the marker says so.
    - Every other section that the same store's pack showed without MEM-1 is still present, byte
      for byte. `pack.tokens` ≤ `PACK_BUDGET`.

    *Catches: the new lane displacing notes, agenda or recent chat; a pack over its budget.*
22. **Request guard.**
    - `PACK_BUDGET` is unchanged, and `test_the_budgets_leave_a_thousand_tokens_for_tool_results`
      passes with the new schema. Core schemas stay between 1,900 and 2,000.
    - With the largest pack, a 2,000-character message and a 600-token `search(chats)` result, a
      request over 6,144 is refused `budget_exhausted` before the model sees it: the
      `FunctionModel` records no request at that size.

    *Catches: Ollama's silent truncation.*
23. **DST dates.** Earlier messages stored at 2026-10-24T22:30Z, 2026-10-25T00:30Z,
    2026-10-25T01:30Z and 2026-10-25T23:30Z (Brussels 00:30 CEST, 02:30 CEST, 02:30 CET and 00:30
    CET the next day) are labelled `2026-10-25 Sun`, `2026-10-25 Sun`, `2026-10-25 Sun` and
    `2026-10-26 Mon`, and keep their seq order. *Catches: UTC dates, and a fixed +01:00 or +02:00
    offset.*
24. **Edited messages.**
    - An owner turn redelivered with different text under the same transport message ID is refused
      by the log (`conversation.py:356-361`), and `earlier` shows the stored text once.
    - An edited WhatsApp message (two retained revisions, the newer one the head) never appears in
      `earlier` or `search(history)`.
    - MEM-1 does not change what `search(messages)` returns for that message. The test records
      today's result (both revisions) with a comment naming F26, so MEM-2 changes it on purpose.

    *Catches: a lane that reads source revisions; a duplicate from a redelivery.*
25. **Production wiring.** In the shape of `tests/integration/test_chat_compose.py`,
    `_runtime_parts` with default settings, then `parts.ask(store)`, gives chat parts whose
    `context` builds a pack with the `earlier` section and the digest line. Its `ChatEnv` serves
    `search(history)` and `search(chats)`. *Catches: "built, then not wired" (deep review section
    5.3).*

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
- Measured with the meter, numbers only: core schema tokens before and after; the largest `earlier`
  section on the worst-case store of item 3; `pack.tokens` and `dropped` on the rich store of item 21.
- Whether the `search` schema changed (it does) and which pack lines changed. The integration owner
  then runs `tests/local/test_chat_local.py` three times on the laptop before the merge (lessons,
  8 Nov). The slice never runs it.

**Existing tests to change on purpose, not loosen:** none are expected. The pins checked are
`test_chat_context.py:136` (`Messages: 1 may match this message`, still true), the schema-range
tests in `tests/unit/test_chat_budgets.py`, and the scope-marker tests in
`tests/integration/test_chat_honest.py:155-174`. If one of these must change, list it in the report
as a deliberate change.

**Out of scope / follow-ups:**

- **MEM-2 (F26):** only the current revision in search, as sketched in design 8.
- The rest of F28: nothing writes owner-stated notes for the travel preparation; the 3,575-character
  caps against the 480-token share; notes that do not fit are reachable by no tool.
- F23 and F24: eviction blanks replies. MEM-1 makes digest lines citable, so a routine per-chat
  eviction blanks the replies that read the evicted line. The touch on read lowers how often. The
  F23 fix will apply to notes and digest lines alike.
- F13: a pack budget that knows the message's length. MEM-1 leaves the pack's worst case where it is.
- F29: control tokens in hybrid results. The new lanes quote through `untrusted()`.
- Typed-memory recall and `search(memory)` in the lexical profile; neighbouring messages in the
  lexical profile; the migration 026 time range (D4); excluded chats in recall (D5).
- A failure that `AskRetrieval._search` swallows in the hybrid profile; it reports an incomplete
  index today.
- One stop-word set instead of two (`conversation._STOPWORDS` and `memory/stopwords.py`). Merging
  them changes what `related` finds.
- Showing recall in the dashboard's memory panel (teacher proposals section 1.2, panel 6). MEM-1 makes
  stored memory used; showing it is the dashboard work.
- F7: taint is too blunt for tasks.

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
- Checks on the integrated commit (incl. `-m local_model` if the slice touches model calls):
- Ledger updated (`docs/delivery/status.md`): human minutes, AI elapsed, GPU time, provider waits

# Audit: memory / context database and RAG (John AI)

Date 2026-10-28. Read-only audit of `/home/user/personal-assistant-agent` at `integration/runnable-assistant`
(`origin` head `e73b39e`; the checkout is one docs commit ahead, `21de52e`). Branches read through
`git show origin/<branch>:<path>`: `slice/d4.11b-conversation-memory` (`d8fff6e`), `slice/d4.11-ask-john`
(`5411764`), `slice/d7b-procedure-injection` (`a2090df`), `slice/d6.7-run-prepares-and-proposes` (`90fac08`).
Upstream: Hermes `NousResearch/hermes-agent@5938f04`, OpenClaw `openclaw/openclaw@2e5c67e`, read only
(files under `.../scratchpad/upstream/`; nothing downloaded was executed).

Legend. **V** = verified by running code or a query in a scratch copy (nothing in the repo was touched);
**R** = verified by reading code at the cited line; **U** = unverified or inferred.

## 0. Verdict

The data layer is strong and the retrieval layer is competent but not yet production-grade at scale.

* **Memory (context database).** Solid. One canonical, hash-addressed, owner-scoped event/body store; every
  derivative (FTS, chunks, vectors, facts, obligations, runs, pages, calendar slots, staged copies) is removed
  *by event identity* from SQL triggers in the same transaction as the erasure. The owner epoch fences every
  in-flight derivative. This is stronger than either upstream.
* **RAG.** Adequate. Sound design (scope filters before ranking, RRF k=60, generation-pinned vectors, degraded
  modes with reasons, poison-chunk isolation). At 50,000 messages it breaks in four measured places: the
  lexical candidate cap is chosen by recency *before* BM25 (an old rare-term match is lost as soon as the
  query contains one frequent word), the dense lane scans only the newest 8,192 chunks and costs 2.6 s,
  the embedding backfill is quadratic, and the chunk-index catch-up can be starved by 256 blank bodies.
* **Connection.** They share one canonical store, one erasure mechanism and one epoch fence, and are
  assembled side by side in `ContextBuilder`. They are *not* connected semantically: facts are not indexed,
  retrieval is not fact-aware, and the production specialist path uses neither the dense lane nor the
  prompt-admission stack (`OutputGate`/`compile_prompt`/`ContextDraft` run only in tests).
* **Two premises to correct.** (a) `OutputGate` does not retrieve; it re-validates a selection, so there is
  nothing in it to switch to hybrid. Only `NextStepService._execute` (`agents/runtime.py:587`) needs the
  switch. (b) The chunk index's scan flags (`ingest_scan.py`) are computed and stored but no code path consumes
  them (V: `grep` finds no reader outside `chunk_index.py`/`ingest_scan.py`).
* **Versus upstream.** Both Hermes and OpenClaw treat memory as model-writable curated text (Markdown files)
  plus an FTS/vector session search, and compact by LLM summary. Ours is typed facts with evidence, no
  model-writable memory, and code-built context. Copy their *retrieval and text hygiene* ideas, not their
  memory model.

## 1. Architecture map

Owner scoping everywhere: `TrustedContext.owner_id` comes from the transport (`issue_trusted_context`), never
from a model argument. Every table carries `owner_id`; composite FKs `(owner_id, …)`; FTS tables have no owner
column and are always joined to an owner-scoped base table (`chunk_index.py:_FTS_JOIN/_JOINS`,
`retrieval.py:_SOURCE_ROWS`); BM25 statistics are computed from the owner-scoped candidate set, not FTS5's
global ones (`chunk_index.py:798-826`, `_bm25` 966-978).

| Store (migration) | Holds | Written by | Read by | Erasure / retraction | Index |
|---|---|---|---|---|---|
| `source_events` (001, 019) | one row per provider revision, tombstone on erase | sync `publish_batch` (`db/sync.py:320`), `record_source_event` (`db/repositories.py:292`), owner commands (`:306`) | everything | `erase_event_body` (`db/retention.py:39-107`) sets `retention='erased'`; fires all triggers below | |
| `source_bodies` (001) | text once per (owner, content hash) | same | all readers hydrate from here and re-hash (`retrieval.py:_checked`) | deleted when no retained event shares the hash (`retention.py:84-96`); `secure_delete=ON` on every connection (`db/connection.py:96`) | |
| `retrieval_documents` + `evidence_fts` (005) | whole-message copy, legacy "lexical" profile | AFTER-INSERT/UPDATE triggers | `EvidenceRetriever` (`memory/retrieval.py`), only via `ContextBuilder` | triggers 005 delete/reinsert only eligible rows; FTS delete trigger; `secure-delete` + `optimize` (010) ; retraction trigger `019:100` | FTS5 unicode61 |
| `retrieval_chunks` + `retrieval_chunks_fts` (016) | chunks of 4 corpora (personal, observation, reference, workflow) with header, `scan_flags` | `ChunkIndex.index_personal/index_texts` (supervisor `_index_step`, `ops/runtime.py:902-925`; `WorkflowMemory`) | `ChunkIndex.search/hybrid_search`; `HybridEvidenceRetriever`; `WorkflowMemory.search` (lexical only) | `erase_event_chunks` (016:84), `forget_connection_chunks`, `retract_event_derivatives` (019:100), `purge_expired`; FTS delete triggers | FTS5 unicode61 + remove_diacritics 2 |
| `vector_generations`, `chunk_vectors` (022) | float32 L2-normalised 768-d blobs per (owner, model, digest, dim, prefix, chunker) | `DenseIndex.embed_pending` (`memory/dense.py:483`) | `_dense_lane` (`chunk_index.py:846`) | `ON DELETE CASCADE` from the chunk; same-owner/hash/dimension trigger (022:55); old generation deleted when new one completes | none (exact scan) |
| `fact_slots`, `fact_changes`, `fact_supports`, `fact_supersessions`, `entities`, `identity_aliases` (004) | append-only bitemporal typed facts; closed predicate registry (`memory/predicates.py`) | `FactPublishingLinker` (triage output, `ingest/publication.py`), `FeedbackService` (owner corrections), `IdentityService` | `FactService.query` → `ContextBuilder._facts`, `NextStepService`, `ProjectionService` | `erase_memory_payloads` (004:91) nulls `payload_json`, deletes aliases; retraction filtered at read (`validate_evidence`) | PK lookups |
| `obligations`, `obligation_links` (003, 010) | the ledger | `ObligationService` (linker) | handoff, channel commands | `erase_obligation_and_run_text` (010:18) redacts title/due label/next action of the whole chat | |
| `conversation_windows`, `window_events`, `jobs`, `runs`, `episodes` (002, 003) | triage triggers and cached model output | window repo, triage worker | triage, handoff | `runs.output_json` nulled by 010 | |
| `memory_pages`, `memory_page_sources` (007) | deterministic Markdown view of facts | `ProjectionService` (`core_projection.py`): fixtures and, on the d4.11b branch, the owner profile | `ProjectionService.get`, `FeedbackService`; **no model-facing production reader on this branch** | `erase_memory_pages` (007:65) only if no eligible support remains; otherwise stale via epoch | |
| `preparations`, `specialist_runs`, `context_buffers` (006-008) | derived model outputs | `NextStepService`, `OutputGate` (tests only) | replay | invalidated and nulled on every epoch bump (006:19, 007:56, 008:17) | |
| `calendar_slots` (023) | busy/free times, no text | `CalendarProjection.project_event_in` | `calendar_busy` tool, schedule repair | erase/retract/principal triggers (023:62...) | |
| `context_versions.epoch` (005) | per-owner counter, +1 on any insert/update/delete of events, bodies, facts, entities, aliases, retrieval docs, obligations | triggers | every fence (`ContextBuilder`, `NextStepService._fence_in`, `OutputGate`) | | |
| staged copies, quarantine, action payloads, skills (011-013, 018, 024) | other derivatives | various | | each has an erase trigger keyed on identity (013/014/024 use connection+object+revision, not text) | |
| `conversation_turns` + `conversation_turns_fts`, `conversation_sessions` (025, **branch**) | owner chat turns and John's replies | `ConversationLog` (`memory/conversation.py`) | `recent`, `related` (FTS5 OR query, `bm25()`), `live_cited` | owner turn deleted by `erase_conversation_turns` when its own event is erased; reply cascades with it | FTS5 on owner turns only |
| owner profile (**branch**) | `preference.profile.<section>` facts → `owner-profile` page | `OwnerProfile.record` (typed extraction; value must be a verbatim substring of the owner's own chat message) | `OwnerProfile.lines` | message erase → fact payload null (004) → page erased; `forget_chat` | |

Erasure gaps found:

* **R, branch d4.11b.** John's *reply* text is stored in `conversation_turns.text`. It cascades only with the
  owner turn it answers (migration 025). Erasing the *evidence* event it quoted (a WhatsApp message) leaves
  the reply stored; `live_cited` (`conversation.py:411`) only stops it being replayed to the model. Every
  other derivative of that kind is redacted by trigger (010). See improvement 7.
* **V.** `PRAGMA integrity_check` (used by backup verify, `ops/backup.py:484`) does not notice an FTS5
  external-content index drifting from its content table or a bad `delete`; FTS5's own
  `INSERT INTO t(t, rank) VALUES('integrity-check', 1)` does (`checksum mismatch` / `malformed`). There is no
  FTS integrity or `rebuild` call in `src/` (V: grep). See improvement 8.
* **R.** `memory_pages` and `preparations` go stale on *every* epoch bump (any new message). Correct but
  coarse; see improvement 15.
* Not a gap: backups are covered by the deletion manifest re-applied on open (`open_store`, `ops/deletion_manifest.py`).

## 2. Are memory and RAG connected?

Short answer: **yes at the storage and fence level, no at the retrieval level**, and the model-facing production
path uses only the lexical profile.

```
 provider sync ──► source_events + source_bodies (canonical; owner-scoped; erase by identity; epoch++)
                         │ triggers (005,016,019,022,010,023,...)                │ job materialisation
        ┌────────────────┼──────────────────────┐                                ▼
 retrieval_documents  retrieval_chunks      calendar_slots              conversation_windows ──► TRIAGE (tool-free)
 + evidence_fts       + FTS + chunk_vectors  (times only)                 window + ≤10 earlier msgs, no retrieval,
 (legacy "lexical")   ("hybrid" profile)                                  no facts ──► runs ──► FactPublishingLinker
        │                    │                                                          │                │
 EvidenceRetriever    ChunkIndex.hybrid_search                                  fact_changes        obligations
        │             (HybridEvidenceRetriever, only if PA_RETRIEVAL_PROFILE=hybrid     │                │
        │              AND a ContextBuilder is built with it)                           │                │
        └────────────────┬─────────────────────────────────────────────────────────────┘                │
                  ContextBuilder: trigger | history | facts | operational ◄────────────────────────────┘
                         │   (NextStepService builds it as ContextBuilder(store, clock): LEXICAL, runtime.py:587)
                         ▼
           NextStepService → 3 KB `current_context` JSON + calendar_busy tool → SpecialistDraft (validated, cited ⊆ supplied)

 Ask John (planned, d4.11 WIP): code-built blocks = recent turns | related turns (FTS, lexical) | profile (facts → page)
                                | agenda (calendar_slots + bodies) | tasks | evidence (lexical or hybrid)
 OutputGate / compile_prompt / ContextDraft: reachable only from tests (V: grep over src/).
 Evaluation runner: builds ContextRequest → NextStepService → lexical (same default builder).
```

Model-facing path matrix:

| Path | Stores read | Retriever | Notes |
|---|---|---|---|
| Triage (`ingest/triage.py:80-135`) | the closed window + last ≤10 messages of the previous window of the same chat (≤4,096 B) | none | deliberate: tool-free, unchanged input never re-prompted (`runs.completed` cache, `triage_job.py:86`) |
| Next-step specialist (`agents/runtime.py:587-607`) | trigger window, history, ≤8 fact slots, one obligation | `EvidenceRetriever` (lexical, **AND of ≤8 terms**, `retrieval.py:302`) | query on the d6.7 branch = the model-written English obligation title (`agents/handoff.py:183`) |
| Specialist tools (`mcp_servers/context.py`) | the same pinned payload; `calendar_slots` | n/a | `payload > 3072 B` raises `budget_exhausted` (`:51`) |
| Output gate | recheck of sources, facts, ledger | none | tests only |
| Ask John (planned) | turns, profile, calendar, obligations, facts, evidence | FTS5 (turns); `search` = lexical or hybrid | `ask.py` is not on any pushed branch (U); assessed from the brief and the d4.11b files |
| Workflow ladder | `workflow` corpus | `ChunkIndex.search` lexical | `WorkflowMemory` builds `ChunkIndex(store)` without a dense lane (`workflows/memory.py:155`) |
| Evaluation | synthetic index | lexical vs hybrid | `retrieval_eval.py`, 44 docs / 84 queries (V) |

Disconnections, judged:

1. **Owner-command events are excluded from every retrieval path** (`retrieval.py:125-128`, `chunk_index.py:_ELIGIBLE_EVENT`,
   `_scope_sql` 771). *Deliberate and justified*: owner text is evidence for its own fact only, never a search hit,
   so a poisoned query cannot surface `/approve`-shaped text. Cost: conversation recall needs its own path.
2. **Conversation turns are not in the chunk index** (d4.11b handoff decision 1). *Deliberate*: the exclusion above,
   a closed `corpus` CHECK in migration 016, and the FK/erase-by-event design. Cost: turns are lexical only (no dense,
   no fusion), accepted for 500 turns. Not a gap for the pilot; revisit if paraphrase recall of past statements fails.
3. **Dense lane not used by `NextStepService`**. *Gap, already planned.* Note the study design: the retriever must be
   the same frozen configuration across B0-B3 and C0 never retrieves history (plan 24.4); the profile must be written
   into the run manifest before the pilot.
4. **`memory_pages` are not indexed or read by any production model path** (only fixtures; the profile page is the first
   user, on a branch). *Deliberate*: a deterministic view of facts, not a second authority (AD-4, AD-19).
5. **Facts are not retrieval-aware both ways.** `fact_queries()` picks slots by connection (`handoff.py:82-97`); history
   retrieval does not use the facts' evidence events (`history_exact_ids` is never set), and facts do not expand the
   query (entity names, resolved dates). *Gap* (improvement 2).
6. **Scan flags are dead data.** `chunk_index._drafts` (354-376) writes them, `ChunkHit.scan_flags` carries them,
   `HybridEvidenceRetriever` drops them (`EvidenceExcerpt` has no flag field, `core/models.py:603-612`). The module
   docstring says "the context builder … decides what to do with the flags". *Gap* (improvement 10).
7. **`observed_at` is ingestion time, not message time** (`connectors/whatsapp.py:487`, `gmail.py:692` use the clock).
   All retrieval recency, `since` and the lexical scan order use it; source time lives in the anchor, which retrieval
   cannot filter on. After an initial backfill every old message shares one `observed_at`. *Gap* (improvement 9).

## 3. Quality audit (solid / adequate / weak)

| Area | Rating | Evidence |
|---|---|---|
| Canonical store, dedup, idempotence | **Solid** | content-addressed bodies; unique `(owner, connection, provider_id, revision)` (001); `PRAGMA foreign_keys=ON`, WAL, `synchronous=FULL`, `secure_delete=ON` (`db/connection.py:92-103`); triage cache keyed (window, prompt version, model) |
| Erasure / retraction propagation | **Solid** (one gap, §1) | 12 triggers keyed on identity, migrations 004-024; derived FTS and vectors die in the same transaction; tests per store (`test_chunk_index`, `test_dense_lane`, `test_retraction`, `test_intake_erasure`) |
| Owner scoping / isolation | **Solid** | owner in every key; vectors refuse a foreign owner by trigger (022:55); tests "another owner's chunks never appear / never move this owner's scores" |
| Chunking | **Adequate** | messages are one chunk up to 4,096 chars; documents ~256 tokens + 32 overlap on paragraph/heading borders, exact slices (`chunks.py:34-160`); chars/4 estimate. Weak for chat: a hit is an isolated one-liner ("sim"), no thread neighbours |
| Contextual headers | **Solid** | code-built, hashed chat label, trusted author role, source date; free text cleaned (`chunks.py:163-230`); indexed and embedded |
| Query construction | **Weak** | chunk lane: OR of ≤8 raw words, no stop words, no stemming (`chunk_index.py:297-315`); legacy lane: AND of ≤8 words (`retrieval.py:302`); production query = model-written English title (d6.7 `handoff.py:183`) against Portuguese text |
| Lexical ranking | **Adequate, weak at scale** | owner-scoped BM25 (k1 1.2, b 0.75, header 0.5) is right, but candidates are the **newest 512 matches of ANY term** (`chunk_index.py:817`, `SCAN_LIMIT`:104) before BM25. V at 50k: "zebrafishneedle meeting" misses an old exact match; FTS5 `ORDER BY bm25()` for the cap finds it in 34 ms |
| Dense lane | **Weak at scale** | exact cosine over at most the newest 8,192 vectors (`DENSE_SCAN_LIMIT`, :107); always `dense_scan_capped` at 50k; 2.6 s per query, 2.35 s of it SQL (a full scope scan whose temp B-tree carries every 3 KB blob; numpy part ~0.25 s) (V). Cosine floor 0.2 is uncalibrated (docs/operations.md; `dense.py:66`) |
| Fusion | **Solid** | RRF k=60 in exact fractions, ties deterministic, exact-ID pins ≤2 (`fusion.py`, `chunk_index.py:906-950`); crowding: ≤2 chunks per source, identical text once, applied before the lane cut (`_thin` 829, `_diversify` 711) |
| Recency / temporal validity | **Solid for facts, weak for text** | facts bitemporal (valid_at/known_at), `cutoff` as-of, retraction exclusion, observation expiry. No recency prior, no source-time filter (§2.7) |
| Context assembly and budget | **Adequate, wasteful** | three consistent layers in **bytes** (builder `_fit` 6,144 chars of selection JSON, `context_builder.py:486`; `compile_prompt` bytes+256+256 ≤ 6,144, `prompt_compiler.py:297`; wire guard bytes+256 ≤ 6,144, `request_guard.py:62`). Never silent. But 1 byte = 1 token vs measured ~2.6 chars/token (`docs/probes/results.md`): triage has 6,144-256-1,566 (prompt)-1,570 (schema) = **2,752 B** for messages (V); a 20-message window of 140 B each is refused (`triage.py:126-135`) and, by the no-re-prompt rule, never triaged. Drop order is right (candidates → history → facts, never the trigger) |
| Truncation risk (Ollama 8,192) | **Solid** | admission refuses before the call; `max_tokens ≤ 1,024` enforced (`request_guard.py:81`). No post-call tripwire on `usage.prompt_tokens` (the silent-cut signature is ~4,098) |
| Specialist payload | **Weak** | separate 3,072 B cap raises `budget_exhausted` instead of dropping history (`mcp_servers/context.py:50-52`); the builder fits to a different measure; payload omits `history_index_status`/`truncated` (`runtime.py:592-607`). V (synthetic shapes): 6 trigger messages + 8 history hits + 4 facts = 3,491 B → fails. No test covers the cap |
| Citation / provenance / validation | **Solid** | `EvidenceRef` with span offsets and revision; excerpt must equal `quote(body)`; hash re-check at several layers (`context_builder._check_excerpts` 289-324, `validate_evidence`); `SpecialistDraft.source_event_ids ⊆ supplied` (`runtime.py:694`); ledger and fact pins re-read before publish |
| Injection resistance (structural) | **Solid** | model has no write/URL/recipient capability; output typed and validated; external effects only via approval gateway; triage defuses author labels and system tags (`triage_prompt.py:62-85`); procedure block labelled JSON, refused whole if it names a link (d7b) |
| Injection resistance (content-level) | **Adequate** | system prompts say "untrusted data"; no per-source fence in the specialist payload; flags unused (§2.6). **V on d4.11b `ask_text.clean_text`**: tag stripping runs *before* invisible-character removal, so `</evid​ence-data>` survives as `</evidence-data>` (`ask_text.py:30-43`) |
| Poison-chunk isolation | **Solid for embedding, one hole for chunking** | bad inputs isolated by halving, skip list never evicts, fault budget, breaker only on transport failure (`dense.py:541-581`, tests "more than two hundred bad chunks…"). **V hole:** `index_missing_personal` (`chunk_index.py:502-523`) re-offers unindexable events first on every call; 300 whitespace-only bodies starve the index permanently (a later real message is never chunked, hybrid stays `incomplete`) |
| Failure and degraded modes | **Solid** | reasons enum (`DegradedReason`), embedder breaker 60 s, query timeout 5 s, lexical fallback, `IndexStatus` COMPLETE/INCOMPLETE/STALE; health lines in `ops/runtime.py:928-940` |
| Performance at scale (V, 50k messages, 768-d fake embedder, sandbox CPU) | **Weak in four places** | insert 104 events/s; chunking 50k in 42 s; DB 361 MB (7 KB per short message: body, legacy copy + FTS, chunk + FTS, 3 KB vector); legacy search 230-320 ms (190 ms is `_coverage`, a full scan comparing every body); chunk lexical 80-290 ms; hybrid 2.6-3.6 s; `HybridEvidenceRetriever` 4.2-5.0 s; idle `embed_pending` 3.95 s every 30 s; **embedding backfill ~17-55 chunks/s because each batch of 50 re-scans all chunks (0.9 s count + 0.9 s page); the same vectors write in 17 s when the scan is bypassed**; `list_windows` 564 ms at 10k windows, called 2-3 times per triage job (N+1 queries, `db/windows.py:299-316`, `triage_job.py:65-72`) |
| Tests and evaluation | **Adequate** | about 170 retrieval/dense/erasure tests (counted by name in five files) including adversarial scope, quarantine, circuit breaker, stale vector. `retrieval_eval`: 44 documents, 84 queries, fake embedder (computation only); real nomic probe: 20 queries over 200 windows, recall@5 0.93 / @10 0.96 (`docs/probes/embeddings-2026-10-26.json`). No distractor-scale case, no latency, no answer-level metric; plan 24.9 asks for discovery → admitted span → sufficiency separately |

Other observations (R):

* Hybrid selects one excerpt per event from the best chunk, then the builder re-validates against the canonical body.
* `MESSAGE_MAX_CHARS` = 4,096 means one chunk of ~1,000 tokens fits the embedder (`truncate=false`, errors are data faults).
* Embedding model `nomic-embed-text` is English-centred; Portuguese quality is not measured here (U).
* Embedding queries need the second model resident beside `pa-qwen3.5-4b:8k`; probe showed both resident (5.6 GB of 8 GB). The cold first query took 13.7 s for 20 (`embeddings-…json`), above the 5 s query timeout, so the first hybrid query after idle can degrade to lexical (U for the cause).

## 4. Hermes and OpenClaw compared

| Topic | Hermes (`5938f04`, Python) | OpenClaw (`2e5c67e`, TypeScript) | John AI |
|---|---|---|---|
| Session persistence | SQLite `state.db`, WAL, one writer; sessions with lineage (`parent_session_id`, end reasons); FTS5 + trigram + CJK-bigram tables (`hermes_state.py`, `hermes_state_fts.py`); fail-open detach of FTS triggers on corruption | per-agent session store with JSON/SQLite transcripts, `sessions_search`/`sessions_history` (docs/concepts/session-search.md) | `conversation_turns` (branch) + source events; erasable by identity |
| Memory model | `MEMORY.md` (2,200 chars) and `USER.md` (1,375 chars) written **by the model** through the `memory` tool, threat-scanned (`tools/memory_tool_store.py:17-32`, `tools/threat_patterns.py`), frozen snapshot in the system prompt; one external provider plugin at a time (`agent/memory_manager.py`, plugin catalog: honcho, mem0, hindsight, holographic, zvec, lancedb…) | Markdown files `MEMORY.md`, `USER.md`, `memory/YYYY-MM-DD.md`, `DREAMS.md`; model writes on request; background "dreaming" consolidation; provenance tiers gate what enters bootstrap (docs/concepts/memory-architecture.md) | typed bitemporal facts with owner-chat or source evidence; no model-writable memory (H-3) |
| Recall injection and fencing | `<memory-context>` block appended to the **user** message with a "[System note: … authoritative reference data …]"; `sanitize_context` strips fences and pre-wrapped context from provider and model output; streaming scrubber; per-turn dedupe of repeated bullets (`agent/memory_context.py:23-27, 123-185`) | `<active_memory_plugin>` context with open/close tags; query builder strips prior recall and untrusted blocks (`extensions/active-memory/query.ts:buildSearchQuery`) | prompt JSON, labelled materials, "untrusted data" system text; Ask adds `<name-data>` fences (WIP) |
| Context window / compression | `ContextCompressor` (5.7k lines): protect head, token-budget tail, **LLM summary** of the middle, prepared (background) compaction; lean mode adds verbatim user messages, a regex "anchor index" and a recovery footer pointing at `session_search` (`agent/context_compressor.py:932-1082`, `…_tail.py`, `…_window.py`) | compaction with summary, safeguard quality checks (`src/agents/agent-hooks/compaction-safeguard*.ts`), pruning | no compaction; code-built evidence under a hard byte budget; drop order fixed; no model-authored summaries |
| Session search | FTS5 over messages, dedupe by lineage, demote cron sessions, adaptive detail, scroll/read modes around a message, **no LLM**, caps (`tools/session_search_tool.py:1-120`) | `sessions_search` ≤25 hits, 300-char excerpts, 32 KiB budget | FTS5 over owner turns (branch); `search` over chunks |
| Retrieval / embeddings | none in core; vector stores only as optional plugins (catalog only, U) | `memory-core`: SQLite FTS5 + KNN, local or remote embeddings, **weighted merge** with keyword score scaling, temporal decay (30-day half-life on dated notes), **MMR λ0.7**, importance, AND-then-OR keyword fallback, EN/ES/PT… stop words (`extensions/memory-core/src/memory/hybrid.ts`, `mmr.ts`, `temporal-decay.ts`; `packages/memory-host-sdk/src/host/query-expansion.ts:3-312, 632`) | RRF k=60, crowding, exact-ID pins, generation-pinned vectors; no decay, no MMR, no stop words in the chunk lane |
| Citations | `path#Lstart-Lend` in `memory_search` results (`tools.citations.ts`) | message IDs in `session_search` | span-exact `EvidenceRef`, hash-checked |
| Isolation | profile-home scoping for multiplexed gateways (`agent/memory_caller_scope.py`) | per-agent workspaces; `sessions` visibility defaults to "all" across agents | single owner; owner_id in every key; trusted context |
| Deletion | session lineage only; stale FTS tolerated | `memory forget` by session lineage, documented as **not** a general erasure (docs/concepts/memory-provenance.md) | identity-keyed triggers across all derivatives |

What they do better than us: Hermes' deterministic, LLM-free text tools (verbatim-user-message section, anchor index,
recovery footer, bullet dedupe, fence strip on output, threat patterns for exfiltration and role hijack); Hermes'
"scroll around a message" search mode; OpenClaw's stop-word lists in Portuguese, AND-then-OR keyword fallback, MMR and
recency decay, and its explicit "write path is the security boundary" principle. What we do better: erasure, typed
temporal facts, scope-before-rank, degraded modes with reasons, byte-guarded prompts, capability-free model output.

## 5. Ranked improvements (value per effort, best first)

Sizes: S under a day, M a few days, L a week or more. "Slice" = where it belongs.

1. **Lexical candidate selection that survives 50k messages (S).** Change `_lexical_lane` (`chunk_index.py:792-826`,
   `_all_query_terms` 297) so the cap is per-term (rarest terms first, quota `SCAN_LIMIT/len(terms)` of newest matches each,
   rare terms take all) or ordered by FTS5 `bm25()` for *selection only*; drop PT/EN stop words from the query;
   try AND first and fall back to OR (OpenClaw `docs/concepts/memory-search.md`; stop words from
   `packages/memory-host-sdk/src/host/query-expansion.ts:3-312`, `extractKeywords` 632, as data). Also relax the legacy
   AND at `retrieval.py:302` the same way. Test: in `tests/integration/test_chunk_index.py`, an old chunk with a rare word behind
   600 newer common-word matches is returned for "rare common"; plus a case in `retrieval_eval`. Security: none; scope SQL
   unchanged; final BM25 stays owner-scoped. Slice: the dense-lane switch.
2. **Dense-lane switch for the specialist, done properly (S-M).** Inject a `ContextBuilder(retrieval_profile, chunks)` into
   `NextStepService` instead of `ContextBuilder(self.store, self.clock)` (`runtime.py:587`); wire from `app.py`'s `index()`.
   Build `history_query` from validated verbatim quotes (when/destination quotes, entity names) plus title terms instead of the
   English title alone (`handoff.py:183`, d6.7), and pass `history_exact_ids` from the obligation's cited events. Freeze the
   profile in the run manifest for B0-B3. Test: `FunctionModel` specialist receives a paraphrase hit under hybrid; embedder
   down → lexical plus `degraded` in the payload; lexical byte-for-byte golden unchanged (`test_hybrid_context.py`).
   Security: same scope SQL, loopback embedder. Slice: the dense-lane switch.
3. **Specialist payload: fit instead of fail, and report retrieval status (S).** Replace the 3,072 B hard error
   (`mcp_servers/context.py:50-52`) by the builder's drop order; add `history_status`, `truncated`, `degraded` to the payload
   (`runtime.py:592-607`). Test: 6 trigger + 8 history hits succeeds with history trimmed and `truncated=true`. Slice: dense-lane switch.
4. **Indexing hot spots (S).** (a) `index_missing_personal` (`chunk_index.py:502`): walk by `seq` position and/or filter
   `trim(body)<>''`, and remember unindexable `(event, hash)` so 256 blanks cannot starve it (lesson "A cap that evicts is not a
   cap"). (b) `DenseIndex._pending/_pending_count` (`dense.py:612-661`): keep the `after` cursor across batches and avoid the
   double count; V: 17-55 chunks/s now, 2,250/s without the scan. Tests: 300 blank bodies then a real message is indexed; 20k
   chunks embed within a generous bound. Slice: dense-lane switch.
5. **Dense lane at scale (M).** Fetch ids before blobs, push `since`/`cutoff` into `c.created_at` ranges so the
   `(owner, corpus, created_at)` index prunes (EXPLAIN shows the range scan), then cache the normalised matrix per
   generation (50k × 768 × 4 B = 154 MB) and intersect with SQL-eligible ids per query so scope still precedes ranking.
   Test: 50k synthetic, `hybrid_search` < 500 ms and not `dense_scan_capped`. Security: eligibility must come from the same
   scope SQL each query (erasure/retraction visible at once). Slice: new "retrieval at scale", after the switch.
6. **Fix the fence-strip order and scrub model output (S).** In D4.11 `ask_text.clean_text`, remove invisible characters first,
   strip tags to a fixed point, fold fullwidth angle brackets; also scrub fence tags from the model's answer before it is stored
   or rendered (Hermes `agent/memory_context.py:23-27 sanitize_context`, `123-166 _drop_repeated_recall_lines`). Test: the
   zero-width case above plus tag in the answer. Slice: D4.11.
7. **Erase assistant turns that quote erased evidence (S).** Add to migration 025 a trigger on `source_events` erase and on
   `source_retractions` insert: delete (or tombstone) assistant turns whose `cited_json` holds `event:<id>`; same for fact and
   obligation erasure. Test: erase the cited WhatsApp event, reply row gone, FTS untouched, another reply with other citations kept.
   Slice: D4.11 (migration 025 is unmerged).
8. **FTS integrity in doctor and backup verify (S).** Run `'integrity-check', 1` for `evidence_fts`, `retrieval_chunks_fts`,
   `conversation_turns_fts`; on failure `'rebuild'` (the copies are disposable). Do **not** copy Hermes' fail-open trigger detach.
   Test: drift an index (as in the audit script), doctor reports it, repair restores search. Slice: small hardening.
9. **Source time in retrieval (M, needs a migration).** Denormalise the anchor's UTC instant or local date into
   `retrieval_chunks.source_at` with an index; let Ask pass day ranges resolved by `temporal_resolve`; rank "recent" by it.
   Today `observed_at` is ingestion time (`whatsapp.py:487`, `gmail.py:692`). Test: after a backfill, "last Tuesday" returns
   the message sent last Tuesday. Slice: new, schema grant from the integration owner.
10. **Use the scan flags (M).** Carry `scan_flags` into the evidence excerpt and the prompt as per-source `flags`; a
    flagged-only chunk cannot be the sole support of a fact or a proposal without owner confirmation; widen the pattern set
    from Hermes `tools/threat_patterns.py` (`prompt_injection`, `html_comment_injection`, `hidden_div`, `send_to_url`,
    `context_exfil`, `role_hijack`, `leak_system_prompt`) as flags only. Test: an injected message is flagged in the payload
    and changes no decision. Security: never silent drops. Core type change → integration owner.
11. **Calibrated token admission plus a truncation tripwire (M).** Measure an upper bytes-per-token bound per role on PT/EN
    fixture JSON with `pa probe context`, admit by it (keep the wire guard as the final authority), and after each call
    refuse results whose `usage.prompt_tokens` looks like the 4,098 silent-cut signature or plus output exceeds 8,192. Gains
    roughly 2x room for triage and evidence. Test: estimate ≥ measured for every fixture; tripwire unit test. Integration owner.
12. **Scale evaluation and calibration (M).** Extend `retrieval_eval.py` with 1k/10k/50k distractors, latency and degraded rate;
    run `tests/local/test_dense_local.py` once to set `PA_DENSE_MIN_COSINE`; add answer-level sufficiency per plan 24.9.
    Slice: D11.3 comparison pass.
13. **Triage window queries (M).** Replace the repeated `list_windows(CLOSED)` in `triage_job.py:65-72, 89-95` and
    `triage.py:100-107` with indexed lookups (window by last event; previous closed window by connection+resource+opened_at).
    V: 564 ms per call at 10k windows. Test: 10k windows, job overhead < 50 ms.
14. **Neighbour expansion for chat hits (M).** For the top hits, attach ±1-2 adjacent messages of the same resource by
    `seq` as labelled context under the budget (Hermes `tools/session_search_tool.py` scroll mode around a message). Test: a
    "sim" hit arrives with the question it answers. Slice: D4.11 Ask wiring.
15. **Split the epoch (L, design first).** Keep an erasure/retraction/connection fence epoch separate from the content
    epoch, so an unrelated new message no longer invalidates in-flight specialist runs, preparations and pages
    (`005:89`, `007:56`, `008:17`). Measure the `stale_revision` rate on a live run first. Security: any deletion, retraction or
    connection change must still bump the fence. Slice: after the pilot.

Not in the list, optional later: OpenClaw `mmr.ts applyMMRToHybridResults` and `temporal-decay.ts applyTemporalDecayToScore`
as a gated rerank (only if improvement 12 shows duplicate or stale hits; plan 24.9 forbids more machinery without named
misses); Hermes `describe_recall` (`agent/memory_manager.py:409-420`) as a one-line "used N messages, M facts, degraded:
lexical only" in `/why`; Hermes `_build_verbatim_user_section` (`agent/context_compressor.py:954`) and `_build_anchor_index`
(`:1043`) for the Ask recent-turn block when over budget; retiring the legacy `retrieval_documents` copy once hybrid is the
default (storage and `_coverage` cost).

D4.12 (plain-language actions) needs no memory change beyond what D4.11 specifies: owner facts only from first-person owner
messages, reminders created by typed local commands, every external effect through the existing exact-approval path.

### Do not copy from upstream

* Hermes/OpenClaw **model-writable memory** (`memory` tool, "just ask it to remember", dreaming): violates H-3, lets a
  poisoned message persist into every future prompt.
* Hermes' label "authoritative reference data … should inform all responses" (`memory_context.py:181`): our retrieved text
  is untrusted data.
* **LLM summarisation** compaction and Hermes' `query_rewrite` LLM call, OpenClaw's Active Memory recall sub-agent: extra
  model calls against the 8-call/120 s episode, model-authored text re-entering memory, extra injection surface.
* **Weighted-sum fusion** with cosine scaling (OpenClaw `hybrid.ts`): our cosines are uncalibrated; RRF is safer.
* **Fail-open FTS** (Hermes `hermes_state_fts.py` trigger detach) and lineage-only forget: erasure must fail closed.
* External memory provider plugins and hosted embedding providers: no hosted fallback, no off-box data.
* Hermes' `memory_context.py` fence regex as is: it has the same zero-width ordering weakness (R, not executed).

## 6. Method, limits, reproduction

Measured in `…/scratchpad/audit_tmp/` against throwaway SQLite files (imports the repo from `src/`; no repo writes):
`bench.py` (insert, chunk, search timings), `bench2.py`/`bench3.py` (50k searches, needle recall, cap ordering),
`prof.py`/`plan.py` (dense lane profile and query plans), `starve.py` (blank-body starvation), `winbench.py`
(`list_windows` at 10k windows), the `ask_text` branch file (fence bypass), plain `sqlite3` (FTS integrity). Numbers
are from a shared sandbox CPU with the hash-based `FakeEmbedder` (768-d); treat them as relative, not as laptop
latencies. The real `nomic-embed-text` adds 73 ms per text at index time (probe) and an Ollama round trip per query.

Unverified: `ask.py` (not pushed); Portuguese quality of `nomic-embed-text`; whether Ollama 0.40 offers a tokenize
endpoint; cold-load cause of the 13.7 s query batch; Hermes/OpenClaw plugin back ends beyond their catalog entries;
any behaviour of the d6.7 and d7b branches beyond the code read (their full test suites were not run).

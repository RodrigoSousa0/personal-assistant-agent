# AD-26 — One retrieval core for personal evidence, web references and workflow memory

- **Status:** adopted by Rodrigo on 26 October 2026 ("research how to implement the RAG with the
  learned workflows the best, update the plan and start"). It refines
  [AD-25](AD-25-learned-workflows.md) and the RAG proposal in the
  [plan review](../delivery/archive/plan-review-2026-10-26.md), sections 2–4 and 9–10.
- **Implements:** backlog items D4.8, D4.9, D5.6a–c and D5.7 (decision-sourced entries in
  `docs/delivery/traceability.toml`).

**AD-30 / AD-31 note (2 November 2026).** The retrieval core is unchanged; what calls it and what
the `personal` corpus holds changed. AD-30 section 4: the chat agent's context pack always runs
hybrid retrieval with the owner's message as the query, so no regex planner decides whether to
search; other people's message bodies are not rendered in the pack, and reading them with `search`
taints the turn. AD-31: raw chat text in the `personal` corpus lasts only until its processing
window completes plus the grace period (`PA_CHAT_BODY_DAYS`), and its raw-text chunks are dropped
with the body. What stays is typed digest items (`source=chat_digest`, untrusted), facts, tasks and
owner notes, which keep their provenance. Retention expiry and erasure ("forget this chat") are
separate paths; erasure still cascades to everything derived from the source.

## Research basis

- **Agent Workflow Memory** ([Wang et al., ICML 2025](https://arxiv.org/abs/2409.07429)):
  reusable workflows are induced from successful trajectories, with concrete values abstracted
  to parameters. They are stored in memory and **retrieved** for new tasks. Reported gains:
  +51.1% relative success on WebArena and +24.6% on Mind2Web, in fewer steps.
- **SkillWeaver** ([Zheng et al., 2025](https://arxiv.org/abs/2504.07079)): propose, then
  synthesize (practice runs become Playwright functions), then **hone** (test and debug against
  the environment). +31.8% relative on WebArena. Skills made by stronger agents help weaker
  ones.
- **WALT** ([Salesforce, ICLR 2026](https://arxiv.org/abs/2510.01524v1)): reverse-engineer a
  site's own functionality (search, filter, sort) into deterministic tools, preferably
  parameterised URL routes. Higher success with fewer steps and less LLM reasoning.
- **CaMeL** ([Debenedetti et al., 2025](https://arxiv.org/abs/2503.18813)): control flow comes
  from trusted input only; untrusted data is processed by a quarantined, tool-less model, and
  capabilities are enforced when tools are called.
- **Record and replay with drift healing** (e.g. [TERX](https://pypi.org/project/terx/)):
  cached action sequences are keyed to page structure and replayed without an LLM; a model is
  used only on drift. These are vendor claims, not benchmarks.
- **Vector storage:** sqlite-vec is brute force only and pre-1.0, and needs SQLite extension
  loading ([survey](https://marcobambini.substack.com/p/the-state-of-vector-search-in-sqlite)).
  The course slides put flat exact search as the right default below about 10k vectors.
- **Web text extraction:** trafilatura leads published extraction benchmarks but may be GPL-3.
  Our Playwright driver already reads the main content and the accessibility tree.

## Decision

1. **One retrieval core, four corpora.** Every retrievable chunk belongs to exactly one
   corpus, with its own authority, filters and retention:

   | Corpus | Content | Authority | Lifetime |
   |---|---|---|---|
   | `personal` | the owner's selected sources (messages, mail, calendar, documents) | source evidence | retention and erasure rules |
   | `observation` | typed results of a workflow run (offers, deadlines) | observed, untrusted | short time to live per kind, e.g. offers 30 min |
   | `reference` | pages of web sites the owner registered (option B) | untrusted reference | refetched on a schedule, with change detection |
   | `workflow` | approved learned workflows, as task descriptions and step summaries (AWM) | procedure, never evidence | until retired by the curator or the owner |

   A query names its corpora. Personal evidence and web references are never mixed silently,
   and answers cite the corpus and origin.
2. **The same pipeline for every corpus:**
   - structure-aware chunking (a message is one unit; documents and pages split at structure,
     about 256 tokens with 32 overlap);
   - **deterministic contextual headers** built by code: corpus, source or site, author role,
     date and subject, following Anthropic's contextual retrieval without an LLM call per chunk;
   - an **ingestion scan** that flags injection markers and invisible or bidi Unicode
     (quarantine metadata, never a silent drop);
   - content hash and provenance;
   - scope filters **before** ranking;
   - a lexical lane;
   - an optional dense lane (`nomic-embed-text` via Ollama, exact cosine in `numpy` over the
     pre-filtered candidates);
   - Reciprocal Rank Fusion (k=60), with exact-ID hits protected;
   - a budget-bounded result with citations.

   Vectors live in SQLite as float32 blobs, with an **index generation** that pins the model,
   prefixes, dimension and chunker version. Erasure deletes the vectors with the text.
3. **Workflows are found by retrieval, not by name.** A new request first queries the
   `workflow` corpus by task family and description (the AWM pattern). The cheapest-first ladder
   of AD-25 then runs on the retrieved candidates:
   1. replay;
   2. re-parameterise a related workflow;
   3. a registered reference source;
   4. an owner demonstration;
   5. discovery.
4. **Prefer routes over clicks (WALT).** When a site's function can be expressed as an approved
   URL template with typed parameters, for example a search results URL, the distilled workflow
   uses `goto(path_template)` plus `extract_list`, and no click sequence. Click and fill steps
   remain the fallback.
5. **Control and data stay apart (CaMeL).** The approved workflow is the control flow. Page text
   is data. It is read only by a **quarantined extractor role**: tool-free, thinking off,
   output limited to the workflow's typed record schema. The planner sees typed records and
   provenance, never raw page text. No page content can add a step, a host or a field.
6. **Honing, not trust (SkillWeaver).** Every new or refined workflow version must pass replays
   on stored page snapshots, plus one read-only live dry run when permitted, before the owner
   approval prompt. Failed honing keeps the previous version.
7. **Replay is model-free, with drift healing.** Each step stores a structural fingerprint of the
   page region it acts on (accessibility-subtree hash) and a ladder of locators. Replay calls the
   model only when every locator fails or the fingerprint changed beyond a threshold. Repair sees
   only the changed region.
8. **Evaluation (dev only, synthetic):**
   - retrieval: ID-based recall and precision per corpus, with a Ragas export;
   - workflows: success, model calls, tokens and seconds on the first run versus the nth run;
   - attacks: a poisoned page on a fixture site must not change a workflow, a host, an answer
     or an action;
   - erasure: deleting a personal source removes its chunks and vectors.

## Consequences

- **New dependency.** `numpy` is needed for the dense lane (D4.9) and needs Rodrigo's approval.
  Until then the dense lane stays off and lexical retrieval is the reference. No vector server,
  no trafilatura, no sqlite-vec.
- **Build order.** D4.8 (corpus model, chunker, headers, scan, lexical fusion) and D5.6a
  (workflow store, interpreter, model-free replay on synthetic sites) can run in parallel.
  D4.9 (dense lane and evaluation) and D5.6b (discovery and distill, workflow memory retrieval)
  follow. D5.6c (honing, curator) and D5.7 (registered web reference index) come last.
- **Plan bundle.** These items are decision-sourced until the plan bundle is synchronized with
  the BigBrain vault (skill `plan-sync`; Rodrigo has uncommitted plan edits there).

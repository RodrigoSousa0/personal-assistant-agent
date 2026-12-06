# Plan review before finishing the foundation — 26 October 2026

**Status: proposal for Rodrigo's approval. Nothing below is implemented yet.** Author: the Claude
Code orchestrator, on Rodrigo's request to (1) finish the foundation D1–D4 and other important
parts, (2) review the plan first, (3) make the code easy to change when the plan improves,
(4) improve the RAG system using the course material, and (5) improve skills and agents with
ideas from BMAD. D10 waits until this is done.

**Read for this review:** the course deck *04 Semantic Search, Vector Databases & RAG* (all 102
slides), Anthropic's [Contextual Retrieval](https://www.anthropic.com/research/contextual-retrieval),
the [OWASP RAG Security Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/RAG_Security_Cheat_Sheet.html),
the [Ragas documentation](https://docs.ragas.io/en/stable/) and its metric list; Rodrigo's
uncommitted 25–26 October plan work (development plan 24.11–24.12, AD-23/24, FR-13 and the two
research notes `personal-assistant-model-research-2026-10-25.md` and
`personal-assistant-rag-research-2026-10-26.md`); the D1–D3 audit, the delivery ledger and the
code at `main` `8ff8f61`; BMAD's installed agents and workflows (persona agents, layered
`customize.toml`, step files, checklists, readiness check, three-layer adversarial code review,
correct-course and retrospective).

The 26 October RAG research note is already careful and evidence-driven. This review keeps its
rules (scope before ranking, original evidence over summaries, one challenger at a time, stage-level
evaluation, no hidden gold) and adds what the course material and links make concrete.

---

## 1. Where the foundation actually stands (code, not documents)

| Task | State on `main` | What "finished" needs |
|---|---|---|
| D1.1, D1.6 | partial | gate report with recost after the items below; human capacity is Rodrigo's to record |
| D1.2 | done (fixture runtime, MCP, structured output) | — |
| D1.3 | 30-min workload **done 26 Oct** | vision samples, 4k/8k comparison (GPU), embedding comparison if a dense lane is adopted |
| D1.4 | fixture only | owner-present read-only probes (WhatsApp test number, Gmail/Calendar OAuth) — Rodrigo |
| D1.5 | gate built, personal admission refused | encryption at rest + data-dir ACL — Rodrigo's device |
| D2.1–D2.5 | done for fixtures | **restore/recovery fencing** (plan 24.7, H-10) is not implemented |
| D2.6 | CI green on both OSes | Andrei's joint contract/schema review |
| D3.1 | **not implemented** | provider staging, sync batches, query-scoped cursors, atomic publication, competing-batch recovery (AD-3, H-15) |
| D3.2 | synthetic chat done | WhatsApp bridge adapter seam (reconnect, edits/deletes, history request) against a fake; live pairing later |
| D3.3 | **not implemented** | Gmail read adapter against a fake API: history, catch-up, expired history (404) rebuild |
| D3.4 | **not implemented** | Calendar adapter against a fake: sync token (410), recurrence and occurrence identity, ETag, availability coverage |
| D3.5 | router done; `/approve` `/deny` executed via D6 | `/status` `/tasks` `/why` `/pause` `/resume` execution |
| D4.1–D4.7 | fixture-complete, real-model checked | RAG improvements in section 2; ingestion security scan (section 4) |

So "finish the foundation" is mostly **D3 provider adapters against fakes, D3.1 publication, D2
recovery, D3.5 commands, and the D4 RAG upgrade**. The live parts of D1/D3 stay owner work, prepared
as exact instructions.

## 2. RAG: what it is for in this assistant

The course defines RAG as *retrieve → augment → generate*. In a personal assistant there are four
different kinds of "looking things up", and only one of them should be similarity search:

| Need | Mechanism | Similarity search? |
|---|---|---|
| **Original evidence from the owner's selected sources** (messages, emails, calendar entries, Leho pages, documents) to answer "what was said", prepare a next step, or explain "why" | **RAG over source evidence** — the main RAG system | **Yes** (hybrid) |
| Current facts (dates, preferences, availability) with valid/known time | typed temporal fact queries (`memory/facts.py`) | No — exact, owner-scoped, time-aware |
| Personal procedures (skills) | skill registry selection by structured preconditions (D7) | No — skills are not evidence |
| **Online content** (flight offers, Leho changes) | **typed named workflows** (`browser/`), never an open web index | No |

**Answers to your three questions:**

- **Fetch content from the sources?** Yes. That is RAG's main job here: the selected personal
  sources, after intake, become the searchable evidence corpus — owner-scoped, revision-pinned,
  erasable.
- **Online content?** Not as a general web RAG. The plan's egress rules (H-4) forbid a generic
  web/search tool, and the OWASP sheet's poisoning and injection sections are the reason. Online
  content enters only through named, typed workflows (flight search, Leho read). Their observations
  can be stored as **short-lived, provenance-tagged, untrusted evidence for one obligation** (e.g. the
  offers observed for this trip), never as general knowledge. The course's *corrective RAG* idea
  ("if the chunks are bad, search the web") becomes: **check sufficiency → one targeted re-search of
  the owner's sources → otherwise abstain or ask the owner**.
- **Context?** Yes. Retrieved evidence feeds the context builder for the planner and specialist
  (D4.4/D5) and the owner's "why/what do you know" questions, under the existing 6,144-token input
  budget. The triage trigger window and its lead-in stay as they are (they are not retrieval).

## 3. Proposed RAG design (reconciles the course with the 26 October research)

A **retrieval pipeline of pluggable lanes**, configured by a versioned **retrieval profile**. The
current lexical path stays the frozen reference; every enhancement is a lane that can be switched
on per profile and must win on the development evaluation before it becomes the default. That
satisfies both the course (hybrid, fusion, reranking, contextual retrieval and evaluation are
implemented and demonstrable) and the research note (nothing is adopted without measured benefit).

| Stage | Proposal | Course / link basis |
|---|---|---|
| Ingest + chunk | Source-aware windows: a message is one unit; emails/documents split recursively at structure (headings, paragraphs), about 256 tokens with 32 overlap, table header repeated per chunk. Keep source span offsets. | slides 72–78 (recursive default, 256–512 tokens, structure-aware) |
| Contextual header | **Deterministic** contextual retrieval first: code prepends source, chat/thread, author role, date and subject ("From the family chat, 24 Oct 2026, owner reply to a Christmas visit question") before indexing in both lanes. No LLM call per chunk. LLM-written context is a later, separately measured option. | Anthropic contextual retrieval (−35% failures for embeddings, −49% with BM25); research note's "source-window/metadata first" |
| Scope first | Owner, source, retention, cutoff, condition and history-world filters **before** any ranking, in every lane. | OWASP §4, §6; plan AD-5 |
| Lexical lane | Existing reference ranking (phrase priority, own-body scoring). BM25 only with owner-scoped statistics, as the research note requires. | slides 57–58; research note |
| Dense lane (new, opt-in) | One local embedding model served by **Ollama** (`nomic-embed-text` or `embeddinggemma`; no new Python dependency), vectors stored in SQLite next to the evidence, **exact (flat) cosine** over the already-scoped candidate set — a personal corpus is far below the ~10,000 vectors where an ANN index pays off. Pin model, revision, prefix, dimension and chunk rules; a change creates a new index generation. | slides 12, 18, 33, 55 (flat for small data); OWASP §2 (pin versions) |
| Fusion | Reciprocal Rank Fusion, `sum(1/(60+rank))`, exact-ID hits always protected. | slides 59, RRF paper |
| Threshold + budget | Per-lane similarity floor τ calibrated on development cases; dynamic k until the evidence budget (8 events / 4,096 bytes) is full. | slide 86 |
| Rerank (later, opt-in) | Only if evaluation shows ordering misses; a small cross-encoder is a new dependency and resident model, so it needs its own approval. | slides 87–88; research note |
| Sufficiency check | Code checks required facets and qualifiers; at most one targeted follow-up search; then a labelled partial answer or abstention ("I don't know"). | slides 87, 90 (corrective RAG, stop in time) |
| Generate | Retrieved text delimited as data, a reminder after it, citations by evidence ID, answer only from context. | slides 67–69; OWASP §3 |

**Not proposed now:** a vector database server (Chroma, Qdrant), Graph RAG (the existing typed
one-hop relations already cover the multi-hop cases that matter; slide 99 says start with good
hybrid search first), multimodal RAG (waits for the D1 vision gate), late chunking (needs a
long-context encoder).

**Resource rule to change (needs approval):** the plan says one resident model. An Ollama
embedding model is small (about 0.3 GB) and the 30-minute workload peaked at 6.1 of 8.2 GB, so a
second resident model fits on this laptop. Proposal: allow **one generator plus one embedding
model**, both served by Ollama, with embedding work counted in the episode budget as the research
note already specifies.

## 4. RAG evaluation and security

**Evaluation (Ragas-compatible, local):** build a small evaluation harness over the existing
development families. Each row is a question, the retrieved contexts, the answer, a reference answer
and the required evidence IDs. Score it with:

- **Retrieval, no judge model:** ID-based context recall and context precision, and the research
  note's complete-support rate and facet recall.
- **Answer, judge model:** faithfulness and answer relevancy, as Ragas defines them.

The deck warns that a small local model is a weak judge (slide 80). So the judge-based metrics are
**development diagnostics only**, with every score kept. The harness exports Ragas's own dataset
format, so you can run Ragas itself in a separate environment, like `finetune/`. Ragas is not
added to the runtime lockfile, because it brings in LangChain. Lane comparisons use the research
note's rule: one challenger at a time, a frozen reference, and all failures retained.

**Security — OWASP RAG cheat sheet against the code:**

| OWASP control | State | Action |
|---|---|---|
| Access metadata per chunk, filter before similarity (§4, §6) | done (owner/scope before ranking) | keep; extend to the dense lane |
| Cascading deletion incl. derived data (§4) | done (migrations 010–012, secure delete) | extend to vectors and caches |
| Limit chunks/size in context (§3) | done (8 events / 4,096 bytes) | — |
| Delimit retrieved content as data + reminder (§3) | partial (triage prompt) | apply to every role that receives evidence |
| Scan ingested content for injection markers and invisible Unicode (§1) | **missing** | ingestion scanner: flag/quarantine metadata, never silent drop |
| Pin embedding model/version, log per item (§2, §13) | n/a yet | index generation record |
| Attribution with every answer (§5) | partial (evidence IDs) | require citations; unsupported claims fail closed |
| Cache scoping and invalidation (§11) | done (epochs) | — |
| Fail closed (§14) | done | — |
| Logging without raw content (§12) | done | — |
| Red-team tests in CI (§12) | partial | add poisoned document, invisible-Unicode, cross-owner and deletion-resurrection cases |

## 5. Make the code easy to change when the plan changes

1. **Traceability manifest** `docs/delivery/traceability.toml`: each FR/NFR/AD/H and backlog task maps
   to the modules and tests that implement it, or to `not_implemented` with a reason. A unit test
   fails if a mapped path disappears. When the plan changes, the manifest shows exactly which code
   and tests a section touches.
2. **Versioned profiles, not scattered constants:** `RetrievalProfile`, `ModelRoleProfile` and
   prompt versions live in one registry with an ID, a changelog line and a frozen flag (for the
   experiment). A plan change creates a new profile version; old ones stay reproducible.
3. **Layered configuration, the BMAD `customize.toml` idea:** code defaults → repository
   `config/defaults.toml` → local `PA_*` overrides, validated by Pydantic. Only tunables (k, τ,
   window sizes, lane on/off) are configurable; safety invariants (owner scoping, approvals, no
   hidden retries) are code, never configuration.
4. **Extension points as Protocols with registries:** `SourceAdapter`, `RetrievalLane`, `Embedder`,
   `Reranker`, `Verifier`. A new source or lane is a new class plus a registry line, not edits
   across the pipeline.
5. **Decision records** `docs/decisions/ADR-NNN-*.md`, each linking the plan section it implements,
   so a later plan change shows which decision it overturns.

## 6. Skills and agents, BMAD-inspired

**Development agents and skills (`.claude/`):**

- **Keep the four agents and add three:**
  - `plan-reviewer` (BMAD's architect plus readiness check): checks a plan change against the
    code and the traceability manifest, and lists the impacted slices.
  - `test-architect`: risk-based failure cases for each brief, written before implementation.
  - `security-reviewer`: the OWASP LLM and RAG checklist.
- **`slice-reviewer` runs BMAD's three review layers in parallel:**
  - *blind hunter*: reviews without the brief;
  - *edge-case hunter*;
  - *acceptance auditor*.

  The calibration note already showed every review layer finds real defects.
- **Project skills with step files and checklists:**
  - `slice-cycle`: brief, readiness check, implement, three-layer review, integrate with
    exit-code gates, ledger.
  - `plan-sync`: BigBrain to repository snapshot, with the manifest.
  - `integrated-verify`: the four checks, plus the local-model suite only when GPU use is
    allowed.
  - `correct-course`: a plan change leads to impact analysis and updated briefs.
  - `retrospective`: the calibration note.
- **A persistent "lessons" facts file loaded by every agent:**
  - gate on exit codes;
  - keep tests hermetic across operating systems;
  - watch for CRLF line endings;
  - never write over a file you have not read;
  - escape-sequence pitfalls in generated files;
  - stop GPU work when asked.

**Product agents and skills (`src/pa/`):**

- **Role cards:** each runtime role gets one declarative manifest, so a plan change edits one
  place:
  - the roles are triage, orchestrator/planner, schedule/travel specialist, skill author and
    verifier;
  - each manifest records purpose, allowed capabilities, condition-allowed inputs, output schema,
    thinking setting, budget share and prompt version.
- **Personal skills:** the SKILL.md subset gains BMAD-style **steps with expected outputs** and a
  **checklist** that code verifies where possible. There are still no scripts, tools or
  self-activation.

## 7. Proposed order of work

1. **Change-friendly scaffolding:**
   - traceability manifest and its test;
   - profile registry;
   - layered configuration;
   - extension-point protocols.

   These are small and shared, and everything after builds on them.
2. **Development tooling:** the new agents, skills and lessons file (no product code).
3. **D3.1:** provider staging and sync-batch publication (shared schema — integration owner).
4. **Adapters against fakes, in parallel, for Andrei's review:** D3.3 Gmail, D3.4 Calendar and
   the D3.2 WhatsApp bridge seam.
5. **D2 recovery and D3.5 commands:**
   - restore and recovery fencing;
   - `/status`, `/tasks`, `/why`, `/pause` and `/resume` execution.
6. **D4 RAG upgrade:**
   - chunking with contextual headers;
   - ingestion security scan;
   - dense lane and RRF behind a profile;
   - evaluation harness.

   The dense lane is measured against the lexical reference, on the GPU when allowed.
7. **D1 closeout:** the gate report and recost, and exact owner instructions for live probes,
   OAuth, the WhatsApp test number and encryption.

Each step follows the slice cycle with independent review. Implementation stays on fixtures. No
accounts are connected and no hidden gold is touched.

## 8. Decisions needed from Rodrigo

**Answered 26 October 2026:**

1. Dense lane: **allowed and measured.** One embedding model may stay resident next to the
   generator. The lane stays behind a retrieval profile and becomes the default only after it
   beats the lexical reference.
2. Judge: **local judge plus Ragas export.** Retrieval metrics are ID-based. Judge-based metrics
   are labelled diagnostics. No hosted judge.
3. Online content: **open for discussion.** See section 9.
4. Scope: **both** the development tooling and the product role cards and skill format.

The questions as they were asked:

1. Allow a second resident Ollama model for embeddings (dense lane), or keep lexical-only for now?
2. Ragas judge-based metrics: local judge only (diagnostic), or also an optional hosted judge on
   **synthetic** development data in a separate evaluation environment?
3. Confirm: no open-web RAG; online content only through typed workflows as per-obligation evidence.
4. Skills/agents scope: both the development tooling (`.claude/`) and the product role cards and
   skill format, or one of them first?

Your uncommitted plan edits (24.11–24.12, AD-23/24, the research notes) are left untouched. After
approval, the agreed changes go into BigBrain and the repository plan bundle together, with
the manifest, so the plan and code stay in step.

## 9. Online content: options for discussion

The plan's scope already names "bounded websites" as a source (requirements, scope list) and lists
iRail and broad live websites as extensions. Its rules forbid unrestricted browsing and any URL the
model chooses (H-4). So the question is not *whether* web content may enter, but *how much
freedom* the assistant gets in choosing what to fetch.

| Option | What the assistant can fetch | Who chooses the URL or query | Personal data sent out | Risk |
|---|---|---|---|---|
| **A. Typed workflows only** (current plan) | flight offers, Leho announcements and deadlines | code, from a typed request (route, dates) | only the typed fields (e.g. BRU→LIS, 23 Dec) | lowest |
| **B. A + allow-listed reference sources** | pages or feeds the owner registers: a course page, an airline's baggage rules, a public-transport API (iRail), an embassy travel page | the owner registers the source once; code fetches on a schedule or a typed trigger | none: fixed URLs, no query text | low: the content is untrusted text, but its origin is fixed and recorded |
| **C. Open web search** | anything a search engine returns | the model writes the search query | the query itself, which carries personal context ("flight to Lisbon for mum's Christmas") | high: poisoning, injection, privacy leaks; a 4B model is a weak judge of source quality |

With option B, registered reference sources are a third **corpus** next to personal evidence and
observations from a workflow. Like the other two, they get:

- an injection scan, and a hash plus provenance for each fetch;
- a time to live, and change detection that reuses the Leho logic;
- retrieval only inside a delimited data block, never into instructions;
- no path to an effect;
- erasure when the owner removes the source.

Answers would cite these sources as "from <registered source>, fetched <date>". That makes
"public facts the owner chose to trust" possible without giving the model a browser.

**Recommendation: B, built after the D4 RAG upgrade, starting with one source.** A course page
reuses the Leho change detector. iRail adds value for the travel flagship. C stays out of scope:
it conflicts with H-4 and the OWASP guidance, and it would leak personal context to a search
provider.

**What would change the recommendation:** a concrete use case that only open search can serve,
for example "find the cheapest dentist near me". That would be a typed workflow with a fixed
provider (option A), not general web RAG.

## 10. Decision: learned workflows (option D, improved) — adopted 26 October 2026

Rodrigo adopted option D, alongside B, and asked for it to be improved and made more efficient.
It is written up as decision **AD-25** in
[`docs/decisions/AD-25-learned-workflows.md`](../../decisions/AD-25-learned-workflows.md) and as
backlog item **D5.6**, to be built after the foundation and the D4 RAG upgrade.

Each change below improves on the first version of D:

| First version | Improved version | Why it is cheaper or safer |
|---|---|---|
| Open search whenever no workflow exists | **Cheapest-first ladder**, in this order: replay a workflow, reuse a related workflow with new parameters, a registered source, the owner demonstrating once, and open discovery last | most requests never reach search; each rung reports what it cost |
| One workflow per request | **One workflow per task family and site**, filled from typed inputs (one flight workflow serves every route and date); a *recipe* runs several approved sites and code merges their typed results | learn once, reuse for every variant |
| The model writes the workflow | **Learning from a demonstration.** Discovery records an action trace; code removes dead ends and backtracks; the model only *labels* (which typed input fills this field, which element is the price) in small structured calls with thinking off | small labelling tasks suit a 4B model; writing a whole workflow does not |
| The model reads each page on replay | **No model calls on a normal replay.** Code runs the steps, extracts with learned locators and validates with Pydantic; the model is called only when something breaks | the nth run costs browser time only |
| One way to find an element | **A ladder of locators per step**: role + name, label, test ID, text, position near a label. Code tries them in order and reorders them by hit rate; the model repairs only when all fail | most site changes are repaired with no model call |
| Repair reads the whole page | **Repair sees only what changed**: the pruned accessibility snapshot of the failed region, compared with the stored snapshot of the last success | fits the 6,144-token input budget |
| Refine after every run | **Refine on signals, batched**: a fallback locator was used, a step failed, the owner kept choosing a lower-ranked option, or cost went up. Signals merge into one review per workflow (the D7 learning design). A **curator** job run by code merges duplicates, retires workflows unused for 90 days and runs read-only health checks | no model calls while things work |
| Re-run every search | A **short-lived cache of observations** keyed by the hash of the typed request (e.g. 30 minutes for offers); every answer shows when the data was observed | repeated questions make no browser trips |
| Preferences inside the workflow | Preferences stay **facts**; **code ranks** the results by them (as `rank_offers` does today) | one workflow serves changing needs; ranking needs no model |
| Approve every change | **Approval only for what raises risk**: a new host, a new data field sent out, or an effect step. Locator and read-only fixes apply under the D7 non-effect rule | less friction for the owner, with the same safety |

**Safety rules that do not change:**

- **Closed step list.** Steps come from a fixed list and code interprets them.
- **No model-chosen URLs.** URLs come from an approved host plus an owner-approved path
  template; at run time there is no code, no free text and no URL chosen by the model.
- **Isolated discovery.** Discovery runs in a separate read-only profile, submits nothing, and
  builds its search queries only from typed fields.
- **Traceable provenance.** Every step records the page it was learned from, so a poisoned page
  can be traced and the workflow version revoked.
- **Read-only by default.** Workflows search, compare and prepare a handoff. An effect step can
  only call an existing gateway action, with exact approval.
- **No payment, ever.** The workflow stops at the payment page and hands off to the owner.

**Evaluation:**

- **Test sites:** three synthetic local travel sites with different layouts, a fixture search
  engine and one scripted layout change.
- **Measures, comparing the first run with the nth run:**
  - model calls, tokens and browser seconds per request;
  - success rate;
  - which rung of the ladder served the request;
  - repairs that needed no model call.

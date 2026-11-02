# G0 probe results

Measured on Rodrigo's laptop (Windows 11, RTX 4070 Laptop 8 GB) on 22 October 2026 with synthetic
inputs. Raw reports: `runtime-2026-10-22.json`, `context-2026-10-22.json`,
`thinking-2026-10-22.json`. Re-run with `uv run john probe <runtime|context|thinking> --out
docs/probes`. These are measurements of one machine at one time, not guarantees.

## Runtime (D1.2)

| Item | Result |
|---|---|
| Python / platform | 3.12.13 (uv-managed), Windows 11 build 26300 |
| Locked packages | pydantic-ai-slim 2.59.0, pydantic 2.14.1, fastmcp 4.1.3, mcp 2.3.0, openai 3.36.1, httpx 0.28.1, pydantic-settings 2.16.1, tzdata 2026.5 |
| SQLite loaded by Python | 3.53.1 (source 2026-05-05 c88b2201…): FTS5, WAL, foreign keys; includes the WAL-reset fix (fixed from 3.51.3) |
| Time zones | Windows has no system IANA database: without `tzdata`, `ZoneInfo("Europe/Brussels")` failed. With tzdata 2026.5 the 25 Oct 2026 change (03:00 → 02:00) is correct |
| Ollama | 0.40.6, loopback only (127.0.0.1:11434) |
| Agent model | `pa-qwen3.5-4b:8k`, ID `a2a264674625`, Q4_K_M, `num_ctx 8192`, capabilities completion/vision/tools/thinking |
| Residency | `ollama ps`: CONTEXT 8192, 100% GPU, 3.4 GB, only model loaded |
| MCP | In-process FastMCP 4 server: `list_tools`/`call_tool` and a Pydantic AI `MCPToolset` call pass in CI tests; the local model called the MCP tool and used its result (`tests/local`). Negotiated protocol in the test run: `2026-07-28` |

## Context fit (D1.3, plan 24.1)

Needle test: a six-digit code at the start of the prompt, synthetic filler, question at the end.
`prompt_eval_count` from Ollama's native API; thinking off.

| Prompt tokens (counted) | `num_predict` | Code recalled | Notes |
|---:|---:|---|---|
| 444 / 1,683 | 16 | yes / yes | calibration: ~20.7 tokens per filler sentence, ~2.6 characters per token |
| 6,315 | 16 | yes | the proposed 6,144-token input budget fits; prompt processed in 1.56 s |
| 7,007 / 7,393 / 7,756 / 8,044 | 16 | yes | intact up to ~8,044 tokens |
| 6,995 / 7,405 / 7,737 / 8,025 | 1,024 | yes | **prompt + `num_predict` above 8,192 is not rejected** |
| above 8,192 (two sizes) | 16 and 1,024 | **no** | **silently truncated to 4,098 tokens**: HTTP 200, `done_reason: stop`, the start of the prompt is gone |

The OpenAI-compatible route (`/v1`, used by `OllamaModel`) reported 6,313 prompt tokens for the
same text where the native API reported 6,315: the counters agree within 2 tokens.

**Consequences:** the application must count the full rendered prompt (plus tool schemas and the
output reservation) and refuse or rebuild an oversized context before calling the model; Ollama
will neither error nor keep the instructions. Keep the 6,144 / 1,024 / 1,024 budget. A character
ratio is only a rough estimate (2.6 chars/token here; Portuguese chat text will differ), so
calibrate on real fixture text or use the model's tokenizer.

## Thinking (D1.3)

One synthetic Portuguese chat window ("Vens cá a casa no Natal?" / "Sim, depois dos exames. Vejo
voos amanhã."), JSON-schema output, temperature 0, `num_predict` 1,024, three runs each.

| Thinking | Valid JSON | kind = travel, airport = null | Output tokens | Wall time |
|---|---:|---:|---:|---:|
| off | 3 / 3 | 3 / 3 | 40 | ~1.1 s |
| on | 0 / 3 | 0 / 3 | 1,024 (budget exhausted while thinking, ~4,150 characters) | ~17 s |

**Consequences:** triage and extraction run with thinking off. Thinking on cannot fit the
1,024-token output budget or the 120-second episode budget for this task. Quality note for D4: with
thinking off the model returned `time_window: null` and `tentative: false`, so "Natal" was not
extracted as the window; the extraction prompt and schema need work and a test.

## Not yet checked (rest of G0)

Selected WhatsApp/Gmail/Calendar read access and OAuth lifecycle, bank eligibility, flight-data
route, encrypted personal-data location and keyring round-trip, 30-minute representative workload
and GPU stability, CPU vs Ollama embeddings, training/export route (D10), Andrei's machine.

## G0 gate report — 22 October 2026, after slice S1

**Status: partial — fixture work may proceed; personal and live work stays blocked.**

| G0 evidence (plan 13.3, 24.5) | Result | Evidence |
|---|---|---|
| Clean runtime and MCP smoke | pass | `uv sync --locked`; `john doctor --load` "environment ready"; 42 unit + 3 `local_model` tests on `1759a01` |
| Model and context measurements | pass (one machine) | sections above; 8k profile with 6,144 / 1,024 / 1,024 budget |
| Loaded SQLite engine, WAL-reset fix | pass (engine only) | 3.53.1 with FTS5/WAL/foreign keys; migration/backup/restore not yet exercised |
| Shared contracts (D2.2) | v1 frozen for fixtures, **pending Andrei's review** | `src/pa/core/`, `tests/unit/test_contracts.py` (57 tests) on `877591a` |
| Sanitized source coverage (WhatsApp, Gmail, Calendar, Leho, bank, flight site) | not checked | needs Rodrigo/Andrei present; read-only probes only |
| Google OAuth audience, scopes and 7-day expiry | not checked | owner step |
| Bank production eligibility | not checked | owner step; live FR-6 blocked until an eligible route exists |
| Protected storage (keyring, encrypted data root) | not checked | slice S3 (D2.4) builds the gate; personal mode fails closed until then |
| Training route (D10) | not checked | separate environment, later |
| 30-minute workload, VRAM/TDR, embeddings | not checked | later GPU session |

**Decision:** continue with synthetic fixtures (S2 store, S3 modes/secret store, S4 fixture chat and
owner router). No personal data enters any store until the D2.4 storage gate passes. The live parts
of G0 need an owner session; they do not block the fixture flagship.

## Foundation refresh — 22 October 2026, source commit `55257d9`

Rechecked the existing foundation before continuing D4. Locked sync, lint, format and type checks
passed. Offline suite: `480 passed, 1 skipped, 3 deselected in 65.58s` (the skipped check concerns
POSIX permission bits on Windows). Local suite: `3 passed, 481 deselected in 4.21s`, including
structured output and the MCP tool call. The fixture-mode doctor reported `environment ready`:
Python 3.12.13, tzdata 2026.5, SQLite 3.53.1, Ollama 0.40.6, model `pa-qwen3.5-4b:8k`, context
8192, 100% GPU / 3.4 GB, no other resident model.

The Windows sandbox initially blocked cache/temp-file access and loopback sockets. Successful
checks used an ignored workspace cache/temp directory and approved native execution for async
MCP and local-model checks. The doctor used an explicit synthetic fixture data path outside the
repository. Personal data, secrets and live providers were not accessed.

**G0 is still partial.** This refresh did not rerun the context/thinking probes, representative
30-minute workload, encryption/keyring admission, selected-source access or training route.
Core contracts v1.4 and migrations 001–003 still await Andrei's review. Full output summaries,
the existing D4.3 worktree and the continuation checkpoint are recorded in
`docs/delivery/status.md`.

## D1.3 representative workload — 26 October 2026

`uv run john probe workload --minutes 30 --out docs/probes` (report `workload-2026-10-25.json`, UTC
recording date), run by the integration owner on Rodrigo's laptop with GPU use authorized. The
triage role (prompt `triage-v1.1`, `TriageExtraction` schema, thinking off, 1,024-token output
cap) ran continuously, one request at a time, on synthetic windows rotating from a two-message
chat to a lead-in near the input budget.

| Measure | Result |
|---|---|
| Requests in 30 min | 1,070; **1,070 valid structured outputs**, 0 errors, every one `done_reason: stop` |
| Thinking | never emitted (0 of 1,070) |
| Prompt size (Ollama count) | 378–5,701 tokens; 0 above the 6,144 input budget |
| Latency per request | p50 1.50 s, p95 2.61 s, max 2.87 s |
| Residency | `pa-qwen3.5-4b:8k` loaded in all 61 samples, 100% on GPU, context 8192, the only model |
| GPU (whole device, `nvidia-smi`) | peak 6,065 / 8,188 MiB in use; max 79 °C; no driver reset or dropout observed |

**Not covered:** vision samples, a 4k-versus-8k comparison, CPU-versus-Ollama embeddings and
other machines (Andrei's). Synthetic text; one laptop at one time, not a guarantee. The GPU
memory figure includes everything else using the GPU at the time.

## D1.3 vision, 4k/8k context and embedding probes — 26 October 2026

Run by the orchestrator on the RTX 4070 Laptop (8 GB), Ollama 0.40.11, after merging `31cbdd1`.
Synthetic inputs only. Reports: `vision-2026-10-26.json`, `contexts-2026-10-26.json`,
`embeddings-2026-10-26.json`.

**Vision (`john probe vision`, model `pa-qwen3.5-4b:8k`, thinking off, JSON schema per sample).**
Six Playwright-rendered images (two flight offers, a study deadline with a date-only due date, a
receipt with integer minor-unit money, a calendar screenshot on 25 Oct 2026, and a noise image).
Result: 6/6 valid JSON and schema, **27/27 fields exact**, the noise image produced no invented
values. Image prompts cost 405–427 tokens. Wall time p50 1.07 s; the 36.4 s maximum is the first
call loading the model. Peak VRAM 5,527/8,188 MiB. Six samples is a capability check, not an
accuracy estimate.

**Context 4k vs 8k (`john probe contexts`, `pa-qwen3.5-4b:4k` built from `models/Modelfile.4k`).**

| Target prompt | 4k: evaluated tokens / sentinel | 8k: evaluated tokens / sentinel |
|---|---|---|
| 1k | 993 / kept | 993 / kept |
| 3k | 3,053 / kept | 3,053 / kept |
| 3.9k | 3,977 / kept | 3,977 / kept |
| 6k | **2,050 / lost**, output still valid JSON | 6,200 / kept |
| over context (+2,048) | 2,050 / lost | **4,098 / lost** |

Peak VRAM 5,284 MiB (4k) vs 5,503 MiB (8k); p50 1.86 s vs 2.13 s. Decision input for D1.6:
keep 8k. It costs about 0.2 GB and 0.3 s more and holds the 6,144-token input budget, while 4k
silently discards two thirds of a 6k prompt and still returns valid-looking output. The
over-context row reproduces the known silent truncation, so the pre-call budget check stays
mandatory.

**Embeddings (`john probe embeddings`, `nomic-embed-text`, 768 dimensions, prefixes
`search_document: ` / `search_query: `).** With the generator loaded first, **both models stay
100% on the GPU** (peak VRAM 5,620/8,188 MiB), so one generator plus one embedder fits (plan
review decision 1). 200 synthetic windows embed in batches of 50 in 0.49–0.84 s (about 11 ms per
text). Recall@5 0.93 and recall@10 0.96 on the synthetic labelled queries: a sanity screen, not
the D4 evaluation. **Observed issues:** the first run failed with an Ollama error during
embedding (`source_unavailable`), and the rerun succeeded unchanged. In the rerun the 20-query
batch took 13.7 s against about 0.5 s for document batches, which suggests a model reload.
Both are to be watched in the D4 dense-lane work, together with a retry-free latency budget.

## D1.4 live read probes, Gmail and Calendar — 26 October 2026

Owner-present, read-only (`john probe gmail`, `john probe calendar`), after Rodrigo imported his
desktop OAuth client and consented in his browser. The raw reports stay in the owner's data
directory (refused inside the repository). This summary records capability facts only: no identifiers, item counts or account-specific timings.

| | Gmail | Calendar |
|---|---|---|
| Granted scopes | exactly `gmail.readonly` and `calendar.readonly` | same |
| Pagination | pages read up to the probe limit, page token honoured | pages read to the last page |
| Incremental token obtained | yes (mailbox `historyId` from getProfile) | yes (`nextSyncToken` on the last page) |
| Expired-position behaviour | `startHistoryId=1` gives HTTP 404, mapped to `GmailHistoryExpired`, as the D3.3 fake modelled | a bogus sync token gives HTTP 410, mapped to `CalendarSyncTokenExpired`, as the D3.4 fake modelled |
| Page latency | 4.57 s and 4.69 s (one `messages.get` per message) | 0.35 s and 0.15 s |

Findings for D3.3: a full Gmail rebuild costs one request per message (about 0.18 s each), so a
large mailbox rebuild needs batching or a bounded first-sync window. This is recorded as a
follow-up. Message and event content was neither stored nor printed. The consent is in Testing
mode (expires after 7 days). D1.4 for Leho, bank and flights remains open.

## D1.4 live read probe, WhatsApp (read-only, linked device) — 27 October 2026

Owner-present (`john whatsapp pair`, then `john probe whatsapp --minutes 10`), Neonize 0.5.2 on
Windows 11, linked to the owner's main account as a read-only source (AD-27 update of 27
October). The raw report stays in the owner's data directory. Per the repository rule, this
summary records capability facts only: no identifiers, counts of the owner's chats or messages,
or account-specific timings.

| Check | Result |
|---|---|
| Pairing on Windows (QR, linked device) | works; the session resumes in a new process without re-pairing |
| Connection over the probe window | one connect, no disconnects, logouts, stream replacements or connect failures |
| Live inbound message | received and logged as a hashed chat reference; no text stored |
| Duplicates, malformed events, inexact timestamps | none |
| History sync | delivered by the phone at pairing (count only; not ingested by the probe) |
| Reply path | disabled; nothing was sent |

**Open:** no reconnect happened in the window, so the AD-27 fallback trigger "reconnects lose or
duplicate messages" is not yet exercised. A longer run with a forced network drop is needed
before D3.2 is accepted against live data. WhatsApp is a source only; Telegram is the control
channel (slice D3.13).

## Triage on a due-date announcement is borderline — 28 October 2026

Capability fact from the real-model run of `tests/local/test_runner_local.py` (integration
`34e41d3`, synthetic development family dev-c02, temperature 0, thinking off). An announcement of
the form "<the report> is due <date>" is labelled by `triage-v1.3` as a deadline (or invited)
obligation in some runs and as no obligation in others, on the same input and settings. Ollama and
the GPU are not bit-reproducible at temperature 0. When triage labels it, the run takes about five
model calls; when it does not, one call and no obligation. The pipeline's state after the run is
correct either way. This is a measured triage-quality finding, not a pipeline defect, so the local
test asserts only the pipeline invariants (status, budgets, provenance, reset) and checks the
deadline kind only when an obligation exists. A fixed `seed` was not added: `ModelSettings` and the
OpenAI chat model do carry a `seed` key, but the setting would have to go into the shared
`role_settings` used in production, and its effect on Ollama's `/v1` has not been measured.

## Specialist called a tool it was not offered — 28 October 2026

Capability fact from the same laptop run (D6.7 production prepare, research handoff offering
`current_context` and `calendar_busy`). The 4B model read the fixed instruction "schedule_candidates
when available" as an order and called that tool, which was not offered; pydantic-ai rejected the
unknown name and the revision ended as `verifier_failed`. The specialist instructions now name only
the tools the handoff offers, and the failure has its own message.

## Token meter and tool calling on the real model — 2 November 2026

Measured on Rodrigo's laptop by the local integration-owner session at `006cfdb`, Ollama 0.40.13, `pa-qwen3.5-4b:8k`, with synthetic inputs. Raw data: `docs/probes/tokens-2026-11-02.json` and `docs/probes/tools-2026-11-02.json`.

**Token meter** (`john probe tokens`, 22 cases, `/v1`, default weights, no calibration applied):
- **No undercount in any case.** No errors, nothing over the input budget.
- **The estimate over-counts by about 2x.** Actual tokens as a share of the estimate:

  | Case | Plain text | With a tool schema |
  |---|---|---|
  | Overall (mean / max) | 0.516 / 0.705 | |
  | Latin languages | 0.38–0.45 | 0.66–0.71 |
  | Russian, Arabic, Japanese, Chinese | 0.26–0.32 | 0.57–0.64 |

  The current guard therefore leaves about half the 6,144-token input budget unused. It errs in the safe direction.
- **Tool schemas are prompt tokens.** Every case with tools reports far more prompt tokens than the same case without them.
- **Suggested calibration factors: all 1.0.** Nothing needs raising.

**Tool calling** (`john probe tools`, 3 runs per arm):
- **Structured tool calls work on both endpoints.** `/v1` (the endpoint `OllamaModel` uses) and native `/api/chat` each got 3 of 3.
- **No tool calls arrived as text, and 100% of arguments were valid.** OpenClaw's report that `/v1` "breaks tool calling" does not reproduce on this model and version.
- **`reasoning_effort: "none"` on `/v1` really turns thinking off.** It gave 0 of 3 thinking runs and a mean of 36 completion tokens, against 3 of 3 thinking runs and 111 tokens with the setting unset. This matches native `think: false`.
- **`parallel_tool_calls: false` is NOT honoured.** The model made 2 calls in one response in 3 of 3 runs either way. Code must keep handling several calls per response and enforce `tool_calls_limit` itself.

**Chat agent** (`tests/local/test_chat_local.py`, D4.17b, two runs): 11 passed, 4 failed in both runs. One more case failed in the first run only.

| Status | Case | What happened |
|---|---|---|
| Passed | "1+1" | One call, no tool. |
| Passed | Meetings | Names the two events. |
| Passed | "What did Ana say" | Searches, and the turn is tainted. |
| Passed | "Delete it" after a read | Removes the event it was shown. |
| Passed | "Remember aisle seats" | Saved as a statement. |
| Passed | Reply language | English, Portuguese, French, German and Spanish. |
| Failed | A joke | The model called a tool. |
| Failed | "Add dentist Friday 3pm" | No calendar create. |
| Failed | Reply language: Dutch | Answered in English. |
| Failed | A refused calendar write | The model created a task instead and reported it as added. |
| Failed (run 1 only) | No-guess dentist question | The model tried a tool with invalid input. |

These are prompt and guidance problems for a 4B model, tracked as D4.17e (template tuning on the real model).

**Other local suites:** `test_triage_live.py` 1 passed, `test_prepare_local.py` 1 passed.

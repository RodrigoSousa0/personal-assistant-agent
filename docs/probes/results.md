# G0 probe results

Measured on Rodrigo's laptop (Windows 11, RTX 4070 Laptop 8 GB) on 22 October 2026 with synthetic
inputs. Raw reports: `runtime-2026-10-22.json`, `context-2026-10-22.json`,
`thinking-2026-10-22.json`. Re-run with `uv run pa probe <runtime|context|thinking> --out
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
| Clean runtime and MCP smoke | pass | `uv sync --locked`; `pa doctor --load` "environment ready"; 42 unit + 3 `local_model` tests on `1759a01` |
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

`uv run pa probe workload --minutes 30 --out docs/probes` (report `workload-2026-10-25.json`, UTC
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

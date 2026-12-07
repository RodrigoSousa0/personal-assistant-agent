# Third-party notices

Direct dependencies and models, with their licences. Update this file in the same
commit that adds a dependency (`uv add`). Transitive packages are pinned in `uv.lock`.

## Adapted source code

| Upstream / revision | Reused portions / local file | License and notice |
|---|---|---|
| [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent/tree/bf0203a794a07aac3ff764972ab9087baa4e4f4e) | Metadata summaries and content-digest repeat suppression from `agent/skill_utils.py` and `tools/skills_tool_dedup.py`, adapted in `src/pa/skills/context.py` | MIT; Copyright (c) 2025 Nous Research. Full [copyright/permission notice](licenses/Hermes-MIT.txt) retained |
| [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent/tree/5938f04aacee521c07e6e896f68b9e33f33a3697) | Attack shapes and pattern ids from `tools/threat_patterns.py` (prompt injection, system-prompt override, role hijack, prompt leak, HTML-comment and hidden-div injection, send-to-URL, context exfiltration), re-written as ingestion-scan flags in `src/pa/memory/ingest_scan.py` | MIT; Copyright (c) 2025 Nous Research. Full [copyright/permission notice](licenses/Hermes-MIT.txt) retained |
| [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent/tree/5938f04aacee521c07e6e896f68b9e33f33a3697) | Fencing of recalled memory as labelled data, fence-tag stripping and the output scrub of fence notes from `agent/memory_context.py`, and lone-surrogate replacement from `agent/message_sanitization.py`, adapted in `src/pa/agents/ask_text.py` and used by `src/pa/agents/ask.py` | MIT; Copyright (c) 2025 Nous Research. Full [copyright/permission notice](licenses/Hermes-MIT.txt) retained |
| [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent/tree/5938f04aacee521c07e6e896f68b9e33f33a3697) | Ideas and small helpers from `hermes_cli/setup.py`, `setup_quick.py`, `setup_summary.py`, `setup_platforms.py`, `gateway/pairing.py` and `hermes_cli/status_report.py` (pasted-input sanitiser, no-terminal fallback, missing-items-only pass, completion summary, token prompt, pairing code alphabet and lockout, tolerant timestamp in a status line), rewritten in `src/pa/ops/onboard.py` and `src/pa/channel/telegram.py` | MIT; Copyright (c) 2025 Nous Research. Full [copyright/permission notice](licenses/Hermes-MIT.txt) retained |
| [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent/tree/5938f04aacee521c07e6e896f68b9e33f33a3697) | Ideas and small helpers from `hermes_cli/colors.py`, `status.py`, `doctor_report.py`, `setup_summary.py`, `banner.py`, `hermes_logging.py`, `agent/redact.py` and `gateway/pairing.py` (colour gate, aligned status rows, check/fix lines, closing command list, rotating queued log with a token mask, pairing code alphabet, one hour expiry and three pending), rewritten in `src/pa/cli/` and `src/pa/ops/logging.py` (D11.2) | MIT; Copyright (c) 2025 Nous Research. Full [copyright/permission notice](licenses/Hermes-MIT.txt) retained |
| [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent/tree/5938f04aacee521c07e6e896f68b9e33f33a3697) | Ideas and small helpers from `hermes_cli/gateway_windows.py` (the per-user Scheduled Task from Task Scheduler XML with a logon trigger, an interactive token, the least-privilege run level and restart on failure; the `schtasks.exe` wrapper with a hard timeout, the localized access-denied words and console code-page decoding; the throw-away UTF-16 XML file), rewritten in `src/pa/ops/service.py` (D11.3c) | MIT; Copyright (c) 2025 Nous Research. Full [copyright/permission notice](licenses/Hermes-MIT.txt) retained |
| [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent/tree/5938f04aacee521c07e6e896f68b9e33f33a3697) | The two size caps of the agent's memory from `tools/memory_tool.py` (`memory_char_limit` 2,200 characters, `user_char_limit` 1,375), used as the caps of the owner notes and profile lists in `src/pa/memory/notes.py` (S0b). Numbers only, no code: the eviction, history and erasure are this project's own | MIT; Copyright (c) 2025 Nous Research. Full [copyright/permission notice](licenses/Hermes-MIT.txt) retained |
| [odysseus-dev/odysseus](https://github.com/odysseus-dev/odysseus/tree/01566b158e627748f70ac402571f2f78241fb6f9) | Reserve/window arithmetic from `src/context_budget.py`, adapted in `src/pa/agents/context_budget.py` | AGPL-3.0-or-later as specified by upstream README; full [license](licenses/Odysseus-AGPL-3.0.txt) retained |
| [openclaw/openclaw](https://github.com/openclaw/openclaw/tree/2e5c67e203e66b27d598370fba591a2cc91b201c) | English and Portuguese stop-word lists (`STOP_WORDS_GENERAL`) from `packages/memory-host-sdk/src/host/query-expansion.ts`, adapted as data in `src/pa/memory/stopwords.py` | MIT; Copyright (c) 2026 OpenClaw Foundation. Full [copyright/permission notice](licenses/OpenClaw-MIT.txt) retained |
| [openclaw/openclaw](https://github.com/openclaw/openclaw/tree/2e5c67e203e66b27d598370fba591a2cc91b201c) | Ideas and constants from `extensions/telegram/src/network-errors.ts` (a 404 is an authentication failure like a 401; Telegram's `retry_after` read from the error parameters), `sendchataction-401-backoff.ts` (10 percent backoff jitter) and `update-offset-store.ts` (the offset belongs to one bot), rewritten in `src/pa/channel/telegram.py`, `src/pa/actions/outbox.py` and `src/pa/actions/adapters.py` (D11.3a) | MIT; Copyright (c) 2026 OpenClaw Foundation. Full [copyright/permission notice](licenses/OpenClaw-MIT.txt) retained |
| [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent/tree/40804ce4074c561220c4a766e116e07b4873b1c3) | Ideas and small helpers for the chat agent (D4.17b): the `<tool_call>` text parser of the removed `environments/tool_call_parsers/hermes_parser.py` (at `5af672c753^`, closed or cut-off block, JSON name and arguments), the refusal to run truncated tool arguments and the three-strike stop from `agent/turn_tool_validation.py`, the delimiter defanging and untrusted-result wrapper from `agent/tool_dispatch_helpers.py`, and the memory rules from `agent/prompt_builder.py` and `agent/background_review.py` (declarative facts rather than instructions, save only what the conversation grounds), rewritten in `src/pa/agents/chat.py`, `chat_context.py`, `chat_tools.py` and `src/pa/agents/templates/john.agent.md` | MIT; Copyright (c) 2025 Nous Research. Full [copyright/permission notice](licenses/Hermes-MIT.txt) retained |
| [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent/tree/40804ce4074c561220c4a766e116e07b4873b1c3) | Ideas from `hermes_cli/skin_engine.py` (paired light and dark palettes; prompt styles derived from one palette), `banner.py` (art with an info column, wide only where it fits), `cli_render.py` (the light-background ladder without its OSC 11 query) and `cli_panel.py` (a title inlined in the panel rule), rewritten in `src/pa/cli/theme.py`, `art.py` and `render.py` (D11.9a and D11.9b). No art, skin names or colour values are taken | MIT; Copyright (c) 2025 Nous Research. Full [copyright/permission notice](licenses/Hermes-MIT.txt) retained |
| [openclaw/openclaw](https://github.com/openclaw/openclaw/tree/2e5c67e203e66b27d598370fba591a2cc91b201c) | Ideas from `src/agents/system-prompt.ts` (`buildAgentSystemPrompt`: injected files are data, whole files with a truncation marker rather than a cut, a tool result carries no instructions) and the bootstrap budget notice, rewritten as the pack's whole-section drops with a marker in `src/pa/agents/chat_context.py` and the data rules of `src/pa/agents/templates/john.agent.md` (D4.17b) | MIT; Copyright (c) 2026 OpenClaw Foundation. Full [copyright/permission notice](licenses/OpenClaw-MIT.txt) retained |
| [bmad-code-org/BMAD-METHOD](https://github.com/bmad-code-org/BMAD-METHOD/tree/bd70c643a7ec85d1ec2e88076b3fbdd8e4517f41) | The shape of an agent file (frontmatter, one persona with a few principles, rules that carry their reason) and the ideas "ask instead of assuming a direction", "list assumptions" and "never claim what you did not store" from `skills/bmad-agent-pm/SKILL.md`, `skills/bmad-prd/SKILL.md` and the memory-agent templates, in `src/pa/agents/templates/john.agent.md` and `src/pa/agents/agent_template.py` (D4.17b). No text is copied verbatim | MIT; Copyright (c) 2025 BMad Code, LLC. Full [copyright/permission notice](licenses/BMAD-MIT.txt) retained. The BMad name is not used for any product, module or command |
| [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent/tree/bf0203a794a07aac3ff764972ab9087baa4e4f4e) | Ideas from `agent/anthropic_adapter.py`, `agent/prompt_caching.py`, `agent/error_classifier.py`, `agent/rate_limit_tracker.py` and `agent/usage_pricing.py` (the provider SDK imported only when it is used; sampling fields left out for models that reject them; `max_tokens` checked locally as a positive whole number; a failure taxonomy that decides the recovery, keyed here on the provider's `error.type` and not on message text; `retry-after` honoured; usage counted as input plus cache reads and writes and priced from a dated table, shown as an estimate), rewritten in `src/pa/agents/hosted_llm.py` and `src/pa/agents/hosted_usage.py` (D1.7a, AD-34). No code is copied. Prompt caching and the OAuth and Claude Code identity path were read and not taken | MIT; Copyright (c) 2025 Nous Research. Full [copyright/permission notice](licenses/Hermes-MIT.txt) retained |
| [ObsidianUI](https://www.obsidianui.dev) (registry blocks `active-sessions`, `status-bars`, `dashboard-shell`, fetched 6 December 2026) | Motion patterns adapted from the active-sessions, status-bars and dashboard-shell blocks: rows that enter and leave with a short fade and travel, the swap between an action and its confirmation, a strip of health segments, and the sliding active-nav pill (`layoutId`). Re-written on this app's own components, tokens and durations in `app/src/screens/Devices.tsx`, `app/src/screens/More.tsx` (Sources health), `app/src/components/Shell.tsx` and `app/src/styles/console.css`. Their shadcn/Radix primitives, `clsx`/`tailwind-merge`, blur filters and height animation are not taken | MIT; Copyright (c) 2026 ObsidianUI. Full [copyright/permission notice](licenses/ObsidianUI-MIT.txt) retained |

See [reuse decisions and modifications](docs/upstream-reuse.md) and the pinned file hashes in
`docs/upstream-provenance.toml`. Neither full upstream application is a dependency. User authorized
the Odysseus source adaptation on 23 October 2026; its original license remains attached to it.

## Optional extras (not installed by default; `uv sync --extra <name>`)

| Package | Extra | Licence | Used for |
|---|---|---|---|
| [neonize](https://pypi.org/project/neonize/) 0.5.2 ([licence](https://github.com/krypton-byte/neonize/blob/master/LICENSE)) | `whatsapp` | Apache-2.0 | Linked-device WhatsApp bridge for the owner-present D1.4 read probe; its own dependencies (requests, pillow, protobuf, phonenumbers, segno, python-magic-bin, linkpreview, tqdm) are pinned in `uv.lock` |

## Python packages (runtime)

| Package | Licence | Used for |
|---|---|---|
| [pydantic-ai-slim](https://pypi.org/project/pydantic-ai-slim/) with the `openai` extra | MIT | Agent framework; `OllamaModel` |
| [openai](https://pypi.org/project/openai/) (via the extra) | Apache-2.0 | Client for Ollama's OpenAI-compatible API |
| [anthropic](https://pypi.org/project/anthropic/) (via the `anthropic` extra of pydantic-ai-slim; held below 2) | MIT | Client for the opt-in hosted model (Claude API, AD-34); not used unless `PA_MODEL_PROVIDER=anthropic`; approved by Rodrigo 15 Nov 2026 |
| [pydantic-ai-slim](https://pypi.org/project/pydantic-ai-slim/) `mcp` extra, via [fastmcp-slim](https://pypi.org/project/fastmcp-slim/) and [mcp](https://pypi.org/project/mcp/) | Apache-2.0 / MIT | MCP client (`MCPToolset`) |
| [fastmcp](https://pypi.org/project/fastmcp/) | Apache-2.0 | First-party MCP servers |
| [pydantic-settings](https://pypi.org/project/pydantic-settings/) | MIT | `PA_*` settings |
| [httpx](https://pypi.org/project/httpx/) | BSD-3-Clause | Ollama native API (`pa doctor`, `pa probe`) |
| [tzdata](https://pypi.org/project/tzdata/) | Apache-2.0 | IANA time zones on Windows |
| [keyring](https://pypi.org/project/keyring/) | MIT | Secrets in the Windows Credential Manager (`WinVaultKeyring`); no plaintext fallback |
| [playwright](https://pypi.org/project/playwright/) | Apache-2.0 | Named synthetic browser workflows, dedicated profiles and request interception; since AD-42 it also drives the installed Microsoft Edge on the sites the owner approved (watched, read-only) |
| [numpy](https://pypi.org/project/numpy/) | BSD-3-Clause | Exact cosine similarity for the dense retrieval lane (AD-26); approved by Rodrigo 26 Oct 2026 |
| [rich](https://pypi.org/project/rich/) 15.0 | MIT | Styled terminal output for the `john` command line (`src/pa/cli/`): text styles, the live spinner line and the colour system; layout is computed by this project; added by D11.2 |
| [prompt_toolkit](https://pypi.org/project/prompt-toolkit/) 3.0.53 | BSD-3-Clause | Interactive `john` session on Windows and POSIX (`src/pa/cli/`): line editing, slash-command completion, history and the bottom toolbar; imported only by the interactive session and menus; added by D11.9c |
| [wcwidth](https://pypi.org/project/wcwidth/) (prompt_toolkit dependency) | MIT | Terminal cell width of characters, used by prompt_toolkit; not imported by this project; added by D11.9c |
| [starlette](https://pypi.org/project/starlette/) 1.9 | BSD-3-Clause | The John AI app's local server (`src/pa/appserver/`, AD-36); already present through FastMCP, made direct by APP-0; approved by Rodrigo 24 Nov 2026 |
| [zeroconf](https://pypi.org/project/zeroconf/) 0.154 (with its dependency `ifaddr`, MIT) | LGPL-2.1-or-later | Announces the phone listener on the local Wi-Fi as `_john._tcp.local.` (mDNS/DNS-SD, `src/pa/appserver/discovery.py`) so the Android app finds the PC; used unmodified as a dynamically imported library; announcing is best effort and off in fixture runs |
| [uvicorn](https://pypi.org/project/uvicorn/) 0.54 | BSD-3-Clause | Runs the app server inside `john run` (AD-36); already present through FastMCP, made direct by APP-0; approved by Rodrigo 24 Nov 2026 |

## The John AI app (`app/`, built into `src/pa/appserver/static/`, AD-36)

These ship inside the committed build (`npm run build` in `app/`); exact versions are in
`app/package-lock.json`. Development-only packages (Vite, the Vite React plugin, Tailwind's Vite
plugin, TypeScript, Vitest, jsdom, Testing Library and type packages) are not distributed.

| Package or asset | Licence | Used for |
|---|---|---|
| [react](https://www.npmjs.com/package/react), [react-dom](https://www.npmjs.com/package/react-dom) 19.3 | MIT | User interface |
| [motion](https://www.npmjs.com/package/motion) 14.12 | MIT | Component enter and exit, layout and gesture motion (Hyaline's Motion presets) |
| [lucide-react](https://www.npmjs.com/package/lucide-react) 1.71 | ISC | Icons |
| [@noble/hashes](https://www.npmjs.com/package/@noble/hashes) 2.4 | MIT | HMAC-SHA256 and SHA-256 for the paired phone's key, pairing proof and signed writes (AD-39; no `crypto.subtle` over plain HTTP) |
| [qrcode-generator](https://www.npmjs.com/package/qrcode-generator) 2.0 | MIT, (c) Kazuhiko Arase | Draws the phone-pairing QR code in the browser (AD-39); "QR Code" is a registered trademark of DENSO WAVE INCORPORATED |
| [tailwindcss](https://www.npmjs.com/package/tailwindcss) 4.3 (generated CSS only) | MIT | Utility CSS in the built stylesheet |
| Geist and Geist Mono via [@fontsource/geist-sans](https://www.npmjs.com/package/@fontsource/geist-sans) and [@fontsource/geist-mono](https://www.npmjs.com/package/@fontsource/geist-mono) 5.3, Latin subsets | SIL Open Font License 1.1 | The app's typefaces, served locally |
| Hyaline design system v4 (`app/design/hyaline/`, `app/public/hyaline/`) | Rodrigo Eloi De Sousa's own design system; its Lucide icons are ISC | Tokens, `bundle.css`, `bundle.js`, the app icon and component references |
| [KokonutUI](https://kokonutui.com) components, added from the shadcn registry (`@kokonutui`, `app/components.json`) and kept unchanged: `ai-text-loading` 2.0.0 (`app/src/components/kokonutui/ai-text-loading.tsx`, 7 Dec 2026) | MIT, (c) 2025 kokonutUI; the notice travels with each copied component | Specific interactive components: John's "writing" state in the chat (BigBrainUI AI-05) |
| [React Bits](https://reactbits.dev) `StatusMark` (DavidHDev/react-bits, added with `npx shadcn@latest add @react-bits/StatusMark-TS-TW`, 7 Dec 2026), kept unchanged in `app/src/components/StatusMark.tsx` | MIT with the Commons Clause, (c) DavidHDev (react-bits@c58b18c): free to use and change, not to sell as the software itself | John's state mark in the header (BigBrainUI RM-28) and the follow-through ring on a phone's focus card |
| [clsx](https://www.npmjs.com/package/clsx) 2.1 | MIT, (c) Luke Edwards | Class joining in `cn` (`app/src/lib/utils.ts`), which KokonutUI components import |
| [tailwind-merge](https://www.npmjs.com/package/tailwind-merge) 3.7 | MIT, (c) Dany Castillo | Resolves conflicting Tailwind classes in `cn`, so the app's classes override a KokonutUI component's defaults |

## Python packages (development only, not distributed)

| Package | Licence |
|---|---|
| pytest | MIT |
| ruff | MIT |
| pyright | MIT |
| pre-commit | MIT |
| detect-secrets (pre-commit hook) | Apache-2.0 |

## Separate training environment (`finetune/`, optional `train` extra, not in `uv.lock`)

Candidate packages for the D10 route probe. Nothing here is installed by the runtime project;
versions are unresolved until Rodrigo runs `uv lock` in `finetune/`. Licences are the projects'
published licences and must be rechecked against the resolved versions.

| Package | Licence |
|---|---|
| torch | BSD-3-Clause |
| transformers | Apache-2.0 |
| peft | Apache-2.0 |
| bitsandbytes | MIT |
| accelerate | Apache-2.0 |
| safetensors | Apache-2.0 |
| gguf (from llama.cpp) | MIT |
| numpy | BSD-3-Clause |
| sentencepiece | Apache-2.0 |
| protobuf | BSD-3-Clause |
| llama.cpp `convert_hf_to_gguf.py` (used, not vendored) | MIT |
| Qwen3-4B-Instruct-2507 (candidate base checkpoint, downloaded at training time) | Apache-2.0 |

## Models and runtimes (not distributed in this repository)

| Item | Licence | Notes |
|---|---|---|
| Qwen3.5-4B via Ollama `qwen3.5:4b` (digest `d8b0f5e9760c`) | Apache-2.0 | Base of `pa-qwen3.5-4b:8k`; licence text from `ollama show qwen3.5:4b --license` |
| [Ollama](https://github.com/ollama/ollama) | MIT | Local model server, installed separately |

## Hosted services called at run time (not distributed, no code reused)

| Service | Terms | Notes |
|---|---|---|
| [Tavily Search API](https://docs.tavily.com/) (`api.tavily.com`) | Tavily's own terms; the owner's own API key | Optional web search when the owner asks (D5.8). Called with `httpx`, no SDK; only the scrubbed search words and the key are sent. Off until the owner stores a key |

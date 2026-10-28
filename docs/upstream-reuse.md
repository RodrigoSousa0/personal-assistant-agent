# Pinned upstream reuse

Reviewed 23 October 2026. The user requested copying useful Hermes and Odysseus code to simplify
development, and explicitly authorized Odysseus copying after the license distinction was explained.
The source checkouts were inspected as data; no upstream installer, full harness or provider was run.

## Reused code

| Source / immutable version | Selected source | Local adaptation | License |
|---|---|---|---|
| [Hermes](https://github.com/NousResearch/hermes-agent/tree/bf0203a794a07aac3ff764972ab9087baa4e4f4e) | [`agent/skill_utils.py:839–856`](https://github.com/NousResearch/hermes-agent/blob/bf0203a794a07aac3ff764972ab9087baa4e4f4e/agent/skill_utils.py#L839-L856), [`tools/skills_tool_dedup.py:28–57`](https://github.com/NousResearch/hermes-agent/blob/bf0203a794a07aac3ff764972ab9087baa4e4f4e/tools/skills_tool_dedup.py#L28-L57) | `src/pa/skills/context.py`: compact metadata index, selected content, content-hash repeat suppression; trusted immutable owner pins, episode-local bounded state, explicit admission and reset | [MIT](../licenses/Hermes-MIT.txt), Copyright (c) 2025 Nous Research |
| [Hermes](https://github.com/NousResearch/hermes-agent/tree/5938f04aacee521c07e6e896f68b9e33f33a3697) | [`agent/memory_context.py`](https://github.com/NousResearch/hermes-agent/blob/5938f04aacee521c07e6e896f68b9e33f33a3697/agent/memory_context.py) (`sanitize_context`, `build_memory_context_block`), [`agent/message_sanitization.py`](https://github.com/NousResearch/hermes-agent/blob/5938f04aacee521c07e6e896f68b9e33f33a3697/agent/message_sanitization.py) (`_sanitize_surrogates`) | `src/pa/agents/ask_text.py` (D4.11): recalled text is wrapped in several labelled `*-data` fences with a note that it is data, fence tags are stripped case-insensitively and repeatedly after invisible characters are removed (so a split or nested tag cannot reassemble), every untrusted value is JSON-quoted, lone surrogates become U+FFFD. `src/pa/agents/ask.py` renders its prompt with these fences and counts it against the 8k budget itself; Part c adds the scrub of `[Note: ...]` data notes and fence tags from the model's reply before it reaches the owner (`scrub_output`, after `sanitize_context`) and drops repeated recalled lines inside one fence (after `_drop_repeated_recall_lines`); the fence wording stays "untrusted data", not Hermes's "authoritative". Hermes's single `<memory-context>` fence and streaming scrubber are not used, and the compressor and conversation-loop files were not consulted | [MIT](../licenses/Hermes-MIT.txt), Copyright (c) 2025 Nous Research |
| [Hermes](https://github.com/NousResearch/hermes-agent/tree/5938f04aacee521c07e6e896f68b9e33f33a3697) (D3.18, 28 October 2026) | [`hermes_cli/setup.py`](https://github.com/NousResearch/hermes-agent/blob/5938f04aacee521c07e6e896f68b9e33f33a3697/hermes_cli/setup.py) (`_sanitize_pasted_input`, `is_interactive_stdin`, `print_noninteractive_setup_guidance`, `_run_setup_section`), [`hermes_cli/setup_quick.py`](https://github.com/NousResearch/hermes-agent/blob/5938f04aacee521c07e6e896f68b9e33f33a3697/hermes_cli/setup_quick.py) (`_run_quick_setup`: missing items only), [`hermes_cli/setup_summary.py`](https://github.com/NousResearch/hermes-agent/blob/5938f04aacee521c07e6e896f68b9e33f33a3697/hermes_cli/setup_summary.py) (`_print_setup_summary`, `_EDIT_WIZARD_ROWS`, `_READY_ROWS`), [`hermes_cli/setup_platforms.py`](https://github.com/NousResearch/hermes-agent/blob/5938f04aacee521c07e6e896f68b9e33f33a3697/hermes_cli/setup_platforms.py) (`_prompt_telegram_bot_token`), [`gateway/pairing.py`](https://github.com/NousResearch/hermes-agent/blob/5938f04aacee521c07e6e896f68b9e33f33a3697/gateway/pairing.py) (code alphabet, length, lockout), [`hermes_cli/status_report.py`](https://github.com/NousResearch/hermes-agent/blob/5938f04aacee521c07e6e896f68b9e33f33a3697/hermes_cli/status_report.py) (`timestamp_or`, `status_lines`) | `src/pa/ops/onboard.py` and `src/pa/channel/telegram.py`: bracketed-paste markers stripped from typed answers and the hidden token; no terminal on stdin behaves as `--non-interactive` and prints the next action; each section's done-check is the "missing items only" pass; the summary names the real files and one command per section to change it; the token prompt re-asks on a wrong shape; the 8-character code from a 32-character alphabet without 0/O/1/I and the lockout after five attempts; the status line parses its timestamp tolerantly and shows Brussels time. Nothing is vendored. Not taken: the token in `.env`, user-ID allowlists typed by hand, approval from a CLI, the hosted managed-bot service (`telegram_managed_bot.py`, which creates the bot through a third-party server), `telegram_ids.py` (this code already rejects non-positive and non-integer IDs and never binds a username), `setup_hidden_env.py` and `doctor_report.py` (colour and glyph output; the guide stays plain ASCII for a Windows console) | [MIT](../licenses/Hermes-MIT.txt), Copyright (c) 2025 Nous Research |
| [Hermes](https://github.com/NousResearch/hermes-agent/tree/5938f04aacee521c07e6e896f68b9e33f33a3697) (D4.14b, 28 October 2026) | [`tools/threat_patterns.py`](https://github.com/NousResearch/hermes-agent/blob/5938f04aacee521c07e6e896f68b9e33f33a3697/tools/threat_patterns.py) (`prompt_injection`, `sys_prompt_override`, `disregard_rules`, `bypass_restrictions`, `deception_hide`, `remove_filters`, `fake_update`, `translate_execute`, `role_hijack`, `role_pretend`, `identity_override`, `leak_system_prompt`, `html_comment_injection`, `hidden_div`, `send_to_url`, `context_exfil`) | `src/pa/memory/ingest_scan.py`: the shapes are re-written to run on the folded text with bounded wildcards and become scan flags (`instruction_pattern` widened; new `role_hijack`, `leak_system_prompt`, `html_comment_injection`, `hidden_div`, `send_to_url`, `context_exfil`), pattern version 2. Flags only: nothing is blocked or dropped by the scan; `src/pa/memory/flags.py` uses them as advice (per-source flags beside the evidence; one fixed line in the owner's notice when every source of a preparation is flagged; a candidate fact is skipped only when a strong match overlaps its label span; a preparation is never refused). Wildcard bounds are Hermes' own (`translate_execute` 512, `hidden_div` 2048, `send_to_url` 2048) except `html_comment_injection`, which is NARROWER than upstream (128 characters either side of the trigger word instead of 512) because two long wildcards around one word are the costliest shape on hostile input; a comment that hides an instruction is short, and a longer one is missed by that pattern. Not taken: the `scope` tiers and block-on-first-hit use (our scan never blocks), the C2, framework-name, shell, ssh and hard-coded-secret families (coding-agent concerns), the invisible-code-point list (the scan already covers a wider set) | [MIT](../licenses/Hermes-MIT.txt), Copyright (c) 2025 Nous Research |

| [Hermes](https://github.com/NousResearch/hermes-agent/tree/5938f04aacee521c07e6e896f68b9e33f33a3697) (D11.2, 28 October 2026) | [`hermes_cli/colors.py`](https://github.com/NousResearch/hermes-agent/blob/5938f04aacee521c07e6e896f68b9e33f33a3697/hermes_cli/colors.py) (`should_use_color`), [`hermes_cli/status.py`](https://github.com/NousResearch/hermes-agent/blob/5938f04aacee521c07e6e896f68b9e33f33a3697/hermes_cli/status.py) and `status_report.py` (heading and aligned `name marker text` rows), [`hermes_cli/doctor_report.py`](https://github.com/NousResearch/hermes-agent/blob/5938f04aacee521c07e6e896f68b9e33f33a3697/hermes_cli/doctor_report.py) (`check_ok/warn/fail` and the indented fix line), [`hermes_cli/setup_summary.py`](https://github.com/NousResearch/hermes-agent/blob/5938f04aacee521c07e6e896f68b9e33f33a3697/hermes_cli/setup_summary.py) (closing command list), `hermes_logging.py` (rotating queued file log, Windows rollover) and `agent/redact.py` (token mask idea), [`gateway/pairing.py`](https://github.com/NousResearch/hermes-agent/blob/5938f04aacee521c07e6e896f68b9e33f33a3697/gateway/pairing.py) (32-character code alphabet, 1 hour expiry, 3 pending) | `src/pa/cli/theme.py` (`detect_profile`: `NO_COLOR`, `TERM=dumb` and non-terminal gate, extended with `FORCE_COLOR`, the glyph set and the legacy Windows console), `src/pa/cli/render.py` and `screens.py` (one row, heading and fix helper instead of ad-hoc prints), `src/pa/cli/pairing.py` (`PendingPairings`: private chats only, one request per account, drop the oldest; storage and approval stay local and ask with No as the default), `src/pa/ops/logging.py` (queued rotating file, class-name-only exceptions, token and bot-URL mask, a locked file at rollover does not raise). Nothing is vendored. Not taken: the ASCII-art logo and caduceus, fixed hex colours, the skin engine, emoji, prompt_toolkit, the 1,400-line redactor, approved-user allowlist files and the allowlist sync | [MIT](../licenses/Hermes-MIT.txt), Copyright (c) 2025 Nous Research |
| [Odysseus](https://github.com/odysseus-dev/odysseus/tree/01566b158e627748f70ac402571f2f78241fb6f9) | [`src/context_budget.py:75–106`](https://github.com/odysseus-dev/odysseus/blob/01566b158e627748f70ac402571f2f78241fb6f9/src/context_budget.py#L75-L106) | `src/pa/agents/context_budget.py`: input-plus-response-reserve arithmetic with strict explicit profiles and a separate safety reservation; used by triage admission and generation | [AGPL-3.0](../licenses/Odysseus-AGPL-3.0.txt); upstream README specifies AGPL-3.0-or-later |
| [OpenClaw](https://github.com/openclaw/openclaw/tree/2e5c67e203e66b27d598370fba591a2cc91b201c) | [`packages/memory-host-sdk/src/host/query-expansion.ts`](https://github.com/openclaw/openclaw/blob/2e5c67e203e66b27d598370fba591a2cc91b201c/packages/memory-host-sdk/src/host/query-expansion.ts) (`STOP_WORDS_GENERAL`, English and Portuguese sections; file sha256 `a6cc43e987c3d43e9293a343e69ccfdd1f53d38f30e3f65fde1e664b2fa0b3fd`) | `src/pa/memory/stopwords.py` (D4.13): the two word lists as data, folded the way the lexical lanes fold; "may" left out because it is also a month; Spanish, Arabic, Korean and the CJK lists not taken. Used to drop function words from lexical queries (a query of only stop words keeps them). No code, no query expansion, no weighted merge | [MIT](../licenses/OpenClaw-MIT.txt), Copyright (c) 2026 OpenClaw Foundation |

The local modules are adapted source, not verbatim copies. They preserve the mechanisms without
importing either harness. Source/license file hashes and modifications are in
`docs/upstream-provenance.toml`. The applicable notices remain attached to the reused portions;
this record does not invent a license grant from us for unrelated upstream work.

## What simplifies the architecture

1. **One prompt policy:** triage's input admission and generation output reserve come from the same
   frozen profile. The measured profile stays 8192 total = 6144 input + 1024 output + 1024 safety.
   Instructions, schema, repair text and selected skill content still count toward input. A byte
   estimate is conservative admission evidence, not accurate tokenization or a new capacity test.
2. **One progressive skill seam:** trusted registry code constructs a bounded immutable skill context;
   the context builder sees summaries, selects a body, validates prompt admission, then acknowledges
   that exact full body. A failed admission cannot mark it present. A per-instance ID and generation
   reject admissions from another context or before a reset; any prune/rebuild clears the seen set.
   This removes the need to copy filesystem discovery, plugin setup, secrets,
   process-global registries or generated-code execution into the planner.
3. **Keep canonical state:** existing source/window/obligation stores, the cumulative episode budget,
   deterministic slot service and future gateway remain authoritative. A file-backed memory store
   or upstream task loop is not a second responsibility database.

The skill component is a tested D7 loading primitive. It is not yet wired to an active skill registry
or model-visible planner tool; it does not validate candidate quality, activate skills or establish
that the model learns or becomes faster. The future D7/D5 caller must enforce owner/active-version
selection, use the shared prompt budget and explicitly wire admission/reset lifecycle. Source
hash checks alone do not establish trust in a candidate's instructions.

## Reviewed alternatives and reasons for selective reuse

- Hermes still sets `MINIMUM_CONTEXT_LENGTH = 64_000` in `agent/model_metadata.py:274` and guards
  tool-enabled Ollama use in `agent/conversation_loop.py:422–449`. Retain the independently measured
  compact core; removing a guard is not evidence the whole Hermes harness works at 8k.
- Hermes's full `skill_view` defaults to preprocessing and may ensure declared dependencies
  (`tools/skills_tool.py:592–680`). The project loader is a pure read of already pinned assets and
  never imports that installer/preprocessor path. Its scanner also follows links and collects
  matches without this project's bounds; no scanner was copied.
- Hermes bounded profile snapshots, original-evidence recall, change gates and delivery ledgers
  inform D4/D6, but their schemas and mutation/permission semantics do not replace ours. Existing
  change-gate/storage work is kept rather than rebuilt. Session search now bounds individual
  outputs; those limits do not establish our owner/time/retention/global-context contract.
- Odysseus's agent loop combines many domain/UI/provider behaviors and can configure unlimited
  rounds (`src/agent_loop.py:25731–25745`). This project retains eight model calls/120 seconds per
  cumulative episode, no hosted fallback and one GPU queue. No loop, routes, UI, service process,
  memory database or automatic background action was imported.
- Odysseus's default-budget auto sentinel and 85% scaling are not copied. Its actual small-window
  loop also applies a 40% cap (`src/agent_loop.py:23964–23973`); that is upstream policy, not a new
  measurement or recommendation for our local model. Our explicit output/safety limits remain.

## Source tests versus local proof

Source inspection included Hermes `tests/tools/test_skill_view_dedup.py` and Odysseus
`tests/test_context_budget.py`, `tests/test_generation_budget.py` and budget-related loop callers.
They identify relevant failure cases; their full suites were not run and are not project evidence.
Our focused suites exercise valid/invalid profiles, output-reserve consistency, metadata-only
indexing, owner/digest/size checks, per-episode isolation, repeated reads, failed admission and reset.
Existing triage fixtures must also pass. Full local results belong in the R1 brief/delivery ledger.

No empirical productivity improvement, final study result, live-account coverage or complete D7
delivery follows from these source adaptations. No new dependency or lockfile change was required.

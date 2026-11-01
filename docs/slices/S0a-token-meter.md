# S0a: count tokens, not bytes (AD-30 section 4)

**Owner direction:** the context database must give the model enough context that it never guesses (Rodrigo, 1 Nov). Read AD-30: `docs/decisions/AD-30-john-ai-chat-agent.md`.

## Problem (review r4, verified in code)

The admission guard and the context renderers treat one byte as one token:
- `src/pa/agents/request_guard.py:25,75`: `INPUT_LIMIT=6144`, and `_account` charges `len(body)+256`.
- `src/pa/ingest/triage_fit.py:33`
- `src/pa/agents/ask.py` (`_estimate` / `fit_prompt`)
- `src/pa/agents/intent.py:467` and `src/pa/agents/tool_slots.py:102` (`estimate_request`)
- `src/pa/agents/prompt_compiler.py:222-275`
- `src/pa/skills/learning.py:157` (`estimate_tokens`)

`docs/probes/results.md` measured about 2.6 characters per token, so every role uses only about 29% of the 8k window. JSON escaping of non-ASCII (`\uXXXX`) inflates bytes further for non-Latin scripts.

## Build

1. **One shared token estimator** in `src/pa/agents/tokens.py`. Every renderer and the admission guard use it; delete the private copies.
   - It must never undercount, so it is conservative per script. It works on the decoded text, never the escaped JSON bytes. Starting weights, overridable by calibration:
     - ASCII and Latin letters: 1 token per 2.4 characters;
     - digits and punctuation: 1 per 1.5;
     - CJK, kana and Hangul: 1 per character;
     - other scripts (Cyrillic, Greek, Arabic, Hebrew, Devanagari, Thai and so on): 1 per 1.6;
     - emoji: 2 each.
   - Add fixed per-message overhead (role tags) and per-request overhead.
   - Count tool schemas as prompt tokens, which is the conservative choice until the laptop probe decides.
   - Keep the function pure and fast: it is called on every render.
2. **Admission guard** (`request_guard.py`).
   - Parse the outgoing JSON body and estimate tokens over the message contents and tool definitions, plus the overhead.
   - Refuse above `INPUT_LIMIT=6144` input tokens, as before, but in tokens. `prompt + num_predict ≤ 8192` stays enforced.
   - Keep `request_hook` as the authoritative last check. It must refuse before transport, as today.
3. **Calibration after each call.**
   - `check_response_usage` already reads the response usage. Record `prompt_eval_count` (or `usage.prompt_tokens`) against the estimate.
   - If the actual count exceeds the estimate, raise the stored calibration factor for that script mix: persist it in settings or the store, take the max with the default, and never lower it below the default.
   - Log only the counts and the ratio, never text.
   - If the actual count exceeds 8192 minus the output budget, flag the role as over budget in health. It must never pass silently.
4. **Renderers.** Switch `ask` `fit_prompt`, `intent`, `tool_slots`, `prompt_compiler`, the skill learning role and the specialist and orchestrator paths to the shared estimator. Each role keeps its token budget from `context_budget.py`, now real tokens.
5. **Evaluation roles stay comparable** (AD-30 section 8). `ingest/triage_fit.py` and any other path used by evaluation conditions B0–B3 and C0 keep their current selection behaviour, byte-based, so the frozen experiment is unchanged.
   - The admission guard still applies to them; it is looser now, so they cannot newly fail.
   - Add a comment and a test that pin the triage selection to the old rule, so a later change is deliberate.
6. **Laptop probe:** `pa probe tokens --out docs/probes`, integration owner only, real model. Through Ollama, send fixed synthetic texts in EN, PT, FR, DE, ES, NL, RU, AR, ZH, JA and emoji, with and without a tool schema. Record `prompt_eval_count` against the estimate.
   - This is the calibration evidence. Do not run it here, since there is no GPU.
   - Unit-test its offline parts with a fake transport.

## Acceptance (each test fails without the change; offline, fakes only)

- The estimate never undercounts on a synthetic multilingual corpus with known Qwen token counts. Include a small checked-in table of 20 strings with their real counts, but only if you can obtain real counts offline; you cannot here. Otherwise test monotonicity, script weights and the JSON-escape independence ("ä" counts the same in a raw string and in a JSON body).
- A 10 KB English ask prompt, which the old guard refused, is now admitted. A prompt whose estimate exceeds 6,144 tokens is refused before transport with `budget_exhausted`.
- Tool schemas are counted.
- Calibration: a fake response with `prompt_eval_count` above the estimate raises the factor, and the next estimate is at least the observed count. The factor never drops below the default.
- The triage selection output is byte-identical to before, on the existing fixtures.
- Each role's renderer uses the shared estimator. A policy test fails if a module defines its own bytes-as-tokens estimate (AST check for `len(...encode` compared to a token limit, or a named private estimator).

## Paths

- **Allowed:**
  - `src/pa/agents/tokens.py` (new), `request_guard.py`, `context_budget.py`, `ask.py` (the fit and estimate only), `intent.py`, `tool_slots.py`, `prompt_compiler.py`, `role_tools.py`, `src/pa/skills/learning.py` (estimate only), `src/pa/ingest/triage_fit.py` (comment and pin test only);
  - `src/pa/ops/probes.py` and the probe CLI wiring;
  - tests, `docs/probes/` (method only, no fake results), `docs/delivery/traceability.toml`.
- **Grant:** the integration owner allows changes to the admission guard and the budget constants for this slice.
- **Forbidden:** changing triage selection, `uv.lock` or migrations; any network or model call.

## Rules

- AGENTS.md applies.
- Commit messages are `S0a: …`, with no AI attribution and never `--no-verify`. Push the branch without force.
- Per-step logs are `s0a-<step>.log` in the scratchpad. Integration runs last, with the maximum timeout.
- Report the commits, the test for each acceptance item, and all 8 gate exit lines.

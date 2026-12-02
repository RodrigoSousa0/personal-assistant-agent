# AD-34: The owner may run inference on the Claude API instead of the local model

- **Status:** adopted by Rodrigo on 15 November 2026.
- **Owner decision, in Rodrigo's words:** "Add the option for the user to use a claude api instead of the local llm". His answers to the four questions that followed, same day:
  1. Which calls may go to the provider: **all roles**.
  2. Default model: "I have a 100 euros monthly budget, you choose." The orchestrator chose `claude-haiku-5-5` (section 3).
  3. New dependency: **add the SDK**.
  4. Timing: **build now, merge when the gate is green**.
- **Amends:**
  - `AGENTS.md`, "Operational inference stays on the local Ollama. No hosted LLM fallback in the application." Now: local by default, hosted by owner opt-in, still no fallback.
  - NFR-1, "Local inference and primary memory". Now: local inference by default; a hosted provider only by owner opt-in; primary memory stays local.
  - Development plan: the user-confirmed boundary "local operational inference", the rejected assumption "All runtime reasoning can use a hosted model", and "Loopback Ollama, cloud disabled, approved destinations only". These describe the default and the evaluated system, not the only allowed configuration.
  - Architecture AD-14 and H-1 (pinned model, digest, template and context). They keep applying to the local profile. A hosted model has no digest to pin.
  - Architecture, "Cloud-disable and loopback are checked at startup". The check stays for the local provider.
  - Backlog, "Operational LLM fallback remains local." There is still no fallback (section 2).
  - AD-27, rejected item "Hosted fallbacks". Still rejected as a *fallback*. This record adds a provider the owner selects.
  - AD-30 section 12.1, Tavily as "the one added outbound host". There are now two: `api.tavily.com` and `api.anthropic.com`.
  - `docs/setup.md`, "No hosted model is used."
- **Unchanged:**
  - H-9: model-backed evaluation allows only pinned loopback Ollama.
  - "Personal data does not enter optional cloud training" (backlog, D10).
  - Model output is untrusted data; code validates it and never executes it.
  - The effects gateway, owner identity and approval rules. A hosted model gets no new capability.
- **Implements:** D1.7 (a: hosted model, wire guard and usage file; b: evaluation refusals; c: owner surfaces; d: role parity and the live check; e: hosted refusals are waits).

The synchronized plan bundle under `docs/plan/` is not edited here. Rodrigo reconciles the NFR-1 and plan wording in the vault; `plan-sync` then brings it in.

## Decision

### 1. One switch, set by the owner

1. `PA_MODEL_PROVIDER` is `ollama` (default) or `anthropic`. Any other value stops the start.
2. The hosted provider also needs an API key in the operating-system keyring (entry `anthropic_api_key`), stored by the onboarding step after it has shown what leaves the machine. The key is never a setting, never in `.env` and never model-facing.
3. Both steps are owner actions in the shell. No model-facing capability can change the provider, the model name or the key.
4. With `anthropic` set and no key stored, model calls fail with a typed `permission_denied`. The application does not start using the local model instead.

### 2. No fallback in either direction

A failed hosted call is a typed failure (`permission_denied`, `rate_limited`, `source_unavailable`, `budget_exhausted`). It never becomes a local call, and a failed local call never becomes a hosted one. Where a prompt goes is decided once, by the owner's setting, so the owner can always say where a given text was sent.

### 3. Model

1. Default `claude-haiku-5-5`, changeable with `PA_CLAUDE_MODEL`.
2. Reason: the owner's budget is 100 euros a month. Background triage runs on every message window, so cost follows volume. Estimated at about 4,000 input and 1,500 output tokens a call, 10,000 calls a month cost about 12 dollars on Haiku 5.5, about 230 on Sonnet 5.5 and about 460 on Opus 5.5. The volume is an estimate, not a measurement.
3. Haiku 5.5 also accepts disabled thinking, so triage and extraction keep "thinking off", which is how they were measured on the local model.
4. **Only models that can do what the harness does are admitted.** Every role runs with thinking off, and the specialist forces a tool call until its mandatory reads have returned (`src/pa/agents/role_tools.py`). A model that cannot switch thinking off, or cannot be forced to call a tool, is refused when the model is built, with a message that names the reason. Today that refuses Opus 5.5, Sonnet 5.5 and the Fable models, and admits Haiku 5.5, Opus 5, Sonnet 5 and the 4.x models. The rule reads the model profile of the installed Pydantic AI; it is not a list of names in this project.

### 4. The same code-owned limits, with their own wire guard

1. One admitted hosted model class. It reaches the provider only through a final-wire guard that allows `POST https://api.anthropic.com/v1/messages` and nothing else: the configured model name, no streaming, no provider-hosted tools, no MCP connector, a bounded `max_tokens`.
2. The input cap stays 6,144 estimated tokens a request, and the episode budget stays 8 model calls and 120 seconds. On the local model the cap protects correctness (Ollama truncates silently). On the hosted model it bounds cost and keeps behaviour comparable.
3. SDK and framework retries are off. A call that fails is reported once.
4. A daily call cap (`PA_CLAUDE_CALLS_PER_DAY`, default 2,000) refuses further calls with `rate_limited`. It is a guard in code and resets with the process. The limit that holds is the spend limit the owner sets in the Anthropic Console.
5. Token calibration is kept per provider, so counts reported by Claude never change the factors measured for the local model.
6. **A monthly budget in code.** `PA_CLAUDE_MONTHLY_BUDGET_USD_CENTS` (default 10,000, which is 100 US dollars; the provider bills in dollars). The hosted model keeps a small usage file under the data folder: calls and reported tokens for the current UTC month. Before each call it adds the worst case of that call (estimated input, full `max_tokens`) to the month's estimated spend; a call that could pass the budget fails with `budget_exhausted` and is not sent. Spend is integer arithmetic over a price table in code, so it is an estimate that can drift from the invoice.
7. **Failures are classified by structure, not by wording.** The HTTP status and the provider's `error.type` field decide the category: a rejected key is `permission_denied`, an unknown model or a malformed request is `invalid_input`, a 429 is `rate_limited`, an exhausted credit balance is `budget_exhausted`, and 5xx, 529, a timeout or a lost connection are `source_unavailable`.
8. **A 429 is honoured.** When the reply carries `retry-after`, the hosted model refuses further calls locally until that time, so a busy worker does not spend calls on a limit that is known to hold.
9. **The count never loses a call and never charges one that was not made.** The worst case of a call is written to the usage file before the request and replaced by the reported usage after the reply, so a crash in between leaves the call counted. A request that provably never left the machine (refused before the wire, or a connection that never opened) gives its reservation and its daily slot back; otherwise a laptop that is offline would spend its month on calls that were never made. A damaged or unreadable usage file is left in place and every call is refused until the owner deletes it: nothing resets the count silently.
10. **Only text and data go to the provider.** A prompt or tool result that holds a file URL, raw bytes or an uploaded file is refused before the call. The model library would otherwise fetch the file with an HTTP client of its own, outside the wire guard.
11. **A refusal before any inference is a wait, not a failure (D1.7e).** When the budget, the daily cap or a pause holds, when no key is stored, or when the provider rejects the key, has no credit or answers 429, no model output exists. The work that asked for the call stays pending and its attempt count does not grow, the status names the reason, and the work is processed when the reason ends. Without this rule the worker would mark every pending window as failed the moment the budget was reached, and it never re-prompts unchanged input.

12. **Two more waits, from the review of the integrated branch (16 November).** A 404 from the one endpoint means the provider does not know the model ID (a retired or mistyped `PA_CLAUDE_MODEL`); a connection that could not be opened sent nothing. Neither says anything about the item that was being read, so both are waits (`model_not_found`, looked at again after 15 minutes; `unreachable`, after one minute) with a sentence of their own. As failures, the first ended every window of a backlog in seconds and the second cost a window one of its twelve tries per knock, so a night without a connection failed it. A triage job that meets any wait inside its first call is handed back with the lease taken out of the count again.
13. **A provider that refuses the request itself stops the drain.** A 400, 413 or 422 still fails the window that was read (it may be that window's fault), but the triage drain stops and looks again with a growing pause, as it does after a 5xx: one answer cannot tell one bad window from a provider that now refuses every request.
14. **One writer at a time on the usage file.** `john run`, the `john` terminal and `john probe claude` are separate processes with a store each. The read, change and write of the file is under an operating-system lock (`src/pa/ops/file_lock.py`); a lock that cannot be had in two seconds refuses the call, like a write that fails. The status read (`month_summary`) takes the same lock for at most one second and reads on without it when busy (busy is not damage), because on Windows a replace onto a file another process has open fails; the replace itself is tried up to five times, 50 ms apart, on `PermissionError` (an indexer or scanner).
15. **A repeated 400 `invalid_request_error` is a wait (`refusing`; Audit2-19b).** A spending limit or an empty balance can come as a 400 with that error type, which a malformed request shares, and the wording is never read. The first such reply fails its window as before; a second within 5 minutes holds hosted work for 15 minutes (`REFUSING_WINDOW`, `REFUSING_WAIT`), so the drain no longer fails a window per knock. A successful call forgets the first. The owner reads the `hosted_credit` sentence: the Console is where to look.

Known and accepted, not built: the daily cap lives in memory and restarts with the process (the monthly budget is in the file and does not); the cap and the budget are shared by everything, so a flood in a selected group chat can use the day's calls before the owner's own question (the owner then reads the wait sentence); the input cap is counted by an estimator that was tuned on the local model and corrected upwards by the usage Claude reports, with no check of its own that a reply's reported input stayed under 6,144.

### 5. Evaluation, probes and local-model tests stay local

`john eval`, the frozen system under test, `john probe` and `pytest -m local_model` refuse the hosted provider. The experiment's claims are about the local model. A stray `PA_MODEL_PROVIDER` in the environment must not change an evaluation run.

### 6. The owner is told what leaves the machine

1. The onboarding step, `john doctor`, `john status` and the setup guide name the active provider and model.
2. Text that says inference stays on this computer is shown only when it is true.
3. The setup guide lists what is sent: every prompt the assistant builds, which includes text from chats, mail, calendar entries and owner notes, including text written by other people.
4. `john doctor` makes no billable call.

### 7. Everything that works on the local model works on the hosted one

Owner requirement, 15 November, in Rodrigo's words: "Everything should work perfectly with the api like it does with the local llm."

1. **Role parity, offline.** Every production role (triage, digest, chat with tools, specialist with its forced reads, owner facts, skill learner, skill candidate, workflow labeller, briefing) runs its real code against the hosted model class and a scripted provider transport, and reaches the same typed outcome it reaches today.
2. **Admission parity.** A request the local guard admits is admitted by the hosted guard. Context that fits locally is never refused on the hosted provider.
3. **Schema parity.** Every role's output schema, as the hosted model sends it, stays inside the provider's documented limits for structured output (no recursive schema, every object closed). Checked offline for each role.
4. **A reply is never refused for its token count.** The local tripwire exists because Ollama cuts a prompt silently. The provider does not, so a hosted reply is used whatever count it reports; the count feeds calibration and the usage file.
5. **One owner-run live check.** `john probe claude` sends one synthetic request per role to the real API and prints pass or fail, tokens and estimated cost per role. It is the only code path that is meant to be run against the real service on purpose, it needs the stored key, and it is never part of an automated suite. Until Rodrigo has run it, parity is proven for the wiring and not for the live service.

### 8. Ideas taken from Hermes

Owner instruction, 15 November: "take inspiration from how hermes uses the claude api". Read as data at commit `bf0203a` (`agent/anthropic_adapter.py`, `prompt_caching.py`, `error_classifier.py`, `rate_limit_tracker.py`, `usage_pricing.py`); nothing was run and no code was copied.

- Taken: the SDK is imported only when the hosted provider is selected; sampling fields are left out instead of sent and dropped; `max_tokens` is checked locally as a positive whole number; a failure taxonomy that decides the recovery (here keyed on `error.type`, not on message text); `retry-after` is honoured; usage is counted as input plus cache reads plus cache writes and priced from a dated table, shown as an estimate, with sub-cent amounts printed to four decimals.
- Considered and not taken: prompt caching. Hermes marks the system prefix and the last three messages, and skips one-shot requests because a marker there only buys a cache write that nothing reads. Most roles here are one request per window, the saving on Haiku 5.5 is a few dollars a month at most, and cached tokens are reported separately, which the calibration would have to learn first. A later slice can add it for the triage instructions once the live check gives real counts.
- Not taken: the OAuth and Claude Code identity path. This project uses a Console API key only.

## Consequences

- **This is the largest egress in the project.** Tavily receives a search query. The hosted model receives the content the assistant reasons about.
- **Erasure does not reach the provider.** "Forget this chat" (FR-32, AD-31) removes local bodies and what was derived from them. What the provider retains follows the provider's own retention terms. The setup guide and the onboarding step say so.
- **Quality on the hosted model is unmeasured.** The prompts and templates were written and measured for `pa-qwen3.5-4b:8k`. No evaluation result in this repository describes the hosted provider.
- **Embeddings stay local.** The dense retrieval lane uses an embedding model on Ollama. Without Ollama, search is lexical, as it already is when the embedding model is missing.
- **Tests stay offline.** Hosted-path tests use a mock transport or `FunctionModel`. A call to the real API is an owner step and is not part of any automated suite.

## Rejected alternatives

- **Hosted for the owner's chat turns only.** Less data leaves, but Ollama and the GPU stay required, which defeats "instead of the local LLM". Rodrigo chose all roles.
- **Automatic fallback to the hosted model when the local one fails.** The owner could no longer say where a text went. Already rejected in AD-27.
- **The provider's OpenAI-compatible endpoint, or a hand-written HTTP client.** No new dependency, but more code to keep correct, and the per-model rules (thinking, sampling, structured output) are already handled by Pydantic AI's `AnthropicModel`.
- **Opus 5.5 or Sonnet 5.5 as the default.** Over the stated budget at the estimated volume.

## Dependency note

`pydantic-ai-slim[anthropic]` brings the `anthropic` SDK (MIT). The SDK is held below version 2: Pydantic AI 2.59 was released against 1.x and constructs `BetaMessageParam`, which SDK 2 turned into a `Union`, so every request raised `TypeError` (found by an offline probe on 15 November 2026). Lift the pin together with a Pydantic AI upgrade, after repeating that probe.

## Code and tests

Filled in as the D1.7 slices are integrated. Briefs: `docs/slices/D1.7a-hosted-model.md`, `docs/slices/D1.7b-evaluation-stays-local.md`, `docs/slices/D1.7c-owner-surfaces.md`, `docs/slices/D1.7d-role-parity.md`, `docs/slices/D1.7e-hosted-waits.md`.

A review on 16 November (outbound clients, runtime paths that need Ollama, tests and owner texts) produced D1.7e, items 9 to 11 of section 4, and the wider scope of D1.7c. Its findings and what was done with each are in the review sections of the briefs.

- Settings contract: `src/pa/ops/config.py` (`ModelProvider`, `model_provider`, `claude_model`, `claude_calls_per_day`, `claude_monthly_budget_usd_cents`, `HOSTED_MODEL_HOST`, `HOSTED_KEY_NAME`); `tests/unit/test_config.py`.
- Every credential shape in use is masked in logs, with or without a label; a count is exempt by its label, never by how its value looks: `src/pa/ops/logging.py` (`mask_secrets`); `tests/unit/test_cli_logging.py`.
- D1.7a, hosted model: `src/pa/agents/hosted_llm.py` (`HostedAnthropicModel`, `build_hosted_model`, `unsupported_model_reason`, the file-part refusal), `src/pa/agents/hosted_guard.py` (the final-wire guard), `src/pa/agents/hosted_usage.py` (`UsageStore`, the price table, `month_summary`), `src/pa/agents/llm.py` (`build_agent_model`, `build_local_model`, `is_guarded_model`, `close_agent_model`), `src/pa/agents/tokens.py` (`estimate_messages_wire`, the hosted calibration file); `tests/unit/test_hosted_llm.py`, `tests/unit/test_hosted_guard.py`, `tests/unit/test_hosted_usage.py`.
- D1.7b, evaluation stays local: `src/pa/evaluation/local_only.py`, the pin in `src/pa/evaluation/runner.py`, the provider check in `src/pa/evaluation/sut_freeze.py`, `local_model_only` on each probe in `src/pa/ops/probes.py`, `tests/local/conftest.py`; `tests/unit/test_evaluation_stays_local.py`.
- D1.7c, owner surfaces: the `claude` section and the provider-aware `model` section in `src/pa/ops/onboard.py`, the hosted checks in `src/pa/ops/doctor.py`, the status rows in `src/pa/cli/views.py`, provider-dependent wording in `src/pa/cli/voice.py`, `console.py`, `screens.py` and `pairing.py`, `docs/setup.md` (the optional Claude API section and section 10), `README.md`, `.env.example`; `tests/unit/test_hosted_owner_surfaces.py`, `tests/integration/test_onboard_claude.py`.
- D1.7e, waits: `src/pa/agents/hosted_wait.py` (`HostedWait`, `WaitReason`, `LateHostedModel`), `model_wait` in `src/pa/agents/llm.py`, `never_reached_model` in `src/pa/ingest/triage_job.py`, `Supervisor._hold_for_model` in `src/pa/ops/runtime.py` (asked before every lease in triage, digest, preparation, the briefing, the owner-facts pass and the skill learner), the sentence per reason in `src/pa/channel/fallback_text.py`; `tests/unit/test_hosted_wait.py`, `tests/integration/test_hosted_waits.py`, `tests/integration/test_hosted_background_waits.py`, `tests/integration/test_hosted_start.py`.
- D1.7d, role parity and the live check: `HostedUnavailable` in `src/pa/agents/hosted_llm.py` (an outage is the model library's error class, as for the local model), the typed-refusal handlers in `src/pa/agents/owner_facts.py` and `src/pa/agents/skill_learner.py`, `src/pa/ops/hosted_check.py` (`john probe claude`, registered in `src/pa/app.py`); `tests/integration/test_hosted_role_parity.py` with `tests/integration/hosted_support.py`, `tests/unit/test_hosted_schemas.py`, `tests/unit/test_hosted_check.py`.

Not run, and the owner's to run: `john probe claude` with a stored key. Until it has passed once, parity with the real API is shown on a scripted transport only.

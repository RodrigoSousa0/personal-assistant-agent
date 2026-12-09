# Lessons (persistent facts for every agent)

Every agent reads this after `AGENTS.md`. It holds mistakes that already happened in this
repository. Every entry was learned the hard way. The orchestrator adds an entry after a
retrospective or a review finding that could recur. Keep each entry to one rule and one reason.

## Verification

- **Gate on exit codes, not on piped output.** `uv run pytest | tail` hides a failure (a red
  migration was once merged this way). Use `echo $?` or `${PIPESTATUS[0]}`, or run the command
  unpiped.
- **A green branch is not evidence.** Acceptance counts only when it is re-run on the
  integrated commit on `main`.
- **Tests must be hermetic across operating systems.**
  - Do not depend on the host's SQLite build or on real-browser timing: inject the profile.
  - Test relaxations live only in `tests/conftest.py`; production limits stay unchanged. The
    browser time limits are widened on every run (AUDIT-REL); only `time_factor` is keyed on
    `CI=true`.
- **Wait for asynchronous events with a bounded loop** (e.g. 50 × 0.1 s with `anyio.sleep`)
  before asserting, not a single check.

## Editing files

- **Never write over a file you have not read.** Append tests to an existing test file; a
  `Write` once replaced a whole gate-replay suite.
- **Replace text only with an anchor that matches exactly once**, and assert that count. A
  replacement of `timeout=1000` once also hit `timeout=10000`.
- **In Git Bash, avoid heredocs with nested quotes and escape sequences.**
  - GNU `sed` reads `\u` as "uppercase the next character", and Python string literals decode
    `\u`.
  - Use the Edit tool, or a Python script that writes bytes with `\n` line endings, to avoid
    CRLF.
- **Stage explicit paths.** Rodrigo often has uncommitted plan edits in `docs/plan/`; never
  stage or overwrite them unless the brief says so.
- **`git rev-parse` takes one revision per call** when you need short IDs.

## Libraries and runtime

- **Pydantic AI 2.59 is not 2.0 or v1.**
  - Check `inspect.signature` before use.
  - Use `MCPToolset`, not `MCPServerStdio`.
  - Use `NativeOutput` with `retries=0` and `ModelSettings(max_retries=0)`.
- **Ollama truncates silently above 8,192 tokens.** Count the full prompt before calling the
  model. Thinking stays off for structured roles: the settings live in
  `src/pa/agents/roles.py`.
- **`nvidia-smi` on Windows needs the inherited environment.** With a minimal environment, NVML
  reports "Unknown Error". Resolve the binary from a trusted absolute path.
- **The GPU belongs to Rodrigo.**
  - Only the orchestrator runs `-m local_model` or `john probe`, and only when Rodrigo allows it.
  - When he asks, stop at once: stop the task and run `ollama stop pa-qwen3.5-4b:8k`.

## Plan and traceability

- **Not every backlog table row is a task.** Review rows like `| D4.4b / Rodrigo |` share the
  prefix. `tests/unit/test_traceability.py` parses only rows of the form `| D<n>.<m> |`.
- **A slice that implements a task updates its entry** in `docs/delivery/traceability.toml` in
  the same commit.
- **Claims follow evidence.** The ledger and demo text once overclaimed what G1/G2 showed. Write
  what ran, on which commit, with which counts.
- **Erase by identity, not by text.** Bodies are shared per (owner, content hash), so a trigger
  keyed on the hash alone erases other messages that happen to say the same thing (migration
  014 fixed the staged-copy trigger from 013).
- **Concurrency needs a compare-and-set on position, not only on version.** Two runs that resume
  one batch double-staged a page until `stage_page` checked the requested page token (D3.1b).
- **The repository is the general harness only.** Nothing derived from the owner's real accounts
  goes into a commit: no message text, contacts, chat or account IDs (hashed ones included),
  bot usernames, client IDs, or counts and timings that describe the owner's own mail, chats or
  calendar. Live-probe reports stay in the owner's data directory; `docs/probes/results.md`
  records capability facts only (works or fails, which API behaviour was observed). Docs use
  placeholders so a second developer can fill in their own accounts.
- **Range-check every untrusted date before arithmetic.** Provider timestamps, invite dates and
  model-extracted quotes reached `astimezone`, `timedelta` and `date.replace` at year 1 or 9999
  and raised `OverflowError`, which no typed handler caught, so one message wedged a queue
  (D3.15 calendar, D4.10 resolver). Reject outside a sane band (1900 or 1970 to 2200) before any
  arithmetic, then backstop with `except (OverflowError, ValueError)`.
- **When authority depends on the sender, the sender is part of the identity.** A delete binds a
  message only if the delete's author is the message's author; a delete with no author binds
  only where the provider guarantees it (Gmail). Head-only checks let a stranger's delete
  displace the author's (D3.16).
- **A check made once at start-up goes stale.** A Google adapter built while the credential was
  account A kept reading after the keyring changed to account B; check before every fetch
  (D3.14a).
- **Ignored words must not make a guess confident.** The due-date resolver silently skipped
  "last", "passada" and "not" and returned a certain future date. Unknown modifiers make the
  result unresolved or uncertain; refusing is cheap, a wrong reminder is not (D4.10).
- **A cap that evicts is not a cap.** A bounded skip list that dropped its oldest entry let 200+
  poison chunks be retried first forever; walk past known-bad rows by position instead (D4.9).
- **The default command path is what people run.** An evaluation that includes not-yet-ready
  conditions by default will be scored by someone; default to the ready set and require an
  explicit opt-in (D8.6).
- **Browser tests are timing-sensitive under load.** A cold Edge or a navigation right after a
  blocked one fails within 5 s on a busy runner; diagnose the failure kind before raising
  timeouts, and never mark the test flaky (D5.6c).
- **"Files that import the touched module" is not the blast radius.** A stop-word list added to
  personal-evidence search reached workflow memory through the shared chunk index and broke site
  disambiguation ("site a" vs "site b") in a test file that imported neither changed module
  (D4.13). Before reporting a change to shared search, tokenising or scoring code, run the whole
  `tests/integration` directory once.
- **Reviewers never check out anything in the main checkout.** The orchestrator runs the gate
  there; use `git show <ref>:<path>` or a scratch worktree (D4.13 review).
- **A test that patches a method must patch the one the code path calls.** D4.13 switched the
  specialist to `build_with_provenance`, and a test that slowed `build` kept passing only because
  the host was slow, then failed on a fast CI runner. Prove the patched behaviour matters: the
  test must fail with the patch removed (active-time test, D4.15 merge).
- **Pass every injected seam all the way down.** The first-run check took no secret store, so on
  a Windows runner the tests read the real (empty) Credential Manager and said "not set up",
  while on Linux the missing keyring made the same test pass. A seam that exists must reach every
  call that touches the real resource (D11.2 merge).
- **Check every gate line before pushing, not a chosen few.** A push condition that tested unit,
  integration and pyright let a red policy suite through (two new workflow modules were never
  classified for the learning-boundary test, D5.6f merge). The orchestrator's push script now
  refuses unless all eight checks report exit 0.
- **Type-check and write tests for Windows, not only the Linux box you run on.** CI runs pyright
  on Windows, where `os.mkfifo` does not exist, and a test that built a search path with a literal
  `:` split `C:\...` in the wrong place. Run `uv run pyright --pythonplatform Windows` too, reach
  POSIX-only `os` attributes with `getattr`, and build paths and search lists with `os.pathsep`
  and `pathlib`, never literal separators (S0a and D11.5 merges).
- **A security review is worth its cost on every slice, including "plumbing".** The token meter
  undercounted rare scripts and digits by up to 6x, which would have let an attacker truncate the
  system prompt; extracted task titles reached the chat prompt untainted. Neither showed in tests
  the slice wrote for itself (S0a, D4.17b reviews).

## Test runs: targeted while building, full once at merge (2 Nov 2026)

The full integration suite takes about 30 minutes in the cloud container. Agents that ran it after every phase spent 1.5 to 2 hours of each slice waiting. When they polled with short `until … sleep` loops, every poll re-read a context of several hundred thousand cached tokens. So:
- **While building a slice:** run ruff, format, pyright (Linux and `--pythonplatform Windows`), unit, policy, contract and recovery, plus only the integration files that touch your change (`-k` or explicit paths).
- **The full integration suite runs once,** in the integration owner's merge gate.
- **For any command over about 2 minutes:** start it in the background and wait for its one completion notice. Never poll it.

## Read-only agents never switch the main checkout (2 Nov 2026)

On 2 Nov a read-only review agent ran `git checkout <commit>` in the orchestrator's checkout while a full gate was running there. The gate then tested a mix of two branches and reported a false failure. So:
- **Review agents run in their own worktree** (`isolation: worktree`) or read with `git show <rev>:<path>` and `git diff`, never `git checkout`.
- **The orchestrator's checkout** belongs to the merge gate alone.

## The full gate needs the two-hour background limit (3 Nov 2026)

The integration suite now takes 50–55 minutes and longer when another test run shares the
machine. A gate started with a 60-minute background limit was stopped before it finished.
- **Start the gate with the 7,200,000 ms limit**, and run nothing else heavy on the machine while it
  runs.
- **Run trial merges' fast suites in a side worktree** before the gate, not during it.

## The chat template's small-talk wording is fragile (8 Nov 2026)

On the real 4B model, one word decides whether a joke opens an invented skill. "just answer; never call skill" passed; "never skill" failed 3 of 3; adding "Why: phones." to the brevity rule brought the joke failures back in 4 of 8 runs.
- **After any edit to `john.agent.md`, the pack header or a tool description**, the laptop reruns `tests/local/test_chat_local.py` three times before the change merges. Offline tests only pin the text.

## A piped check reports the pipe, not the check (16 Nov 2026)

`uv run pytest ... | tail -3` exits with the status of `tail`. A run with one failing test came back "exit code 0" and was committed before the summary line was read.
- **Read the summary line, not the exit code, of a piped check.** `1 failed, 7465 passed` is the result; "exit code 0" is not.
- **When the status must be machine-read,** drop the pipe or count the failures yourself (`grep -c "^FAILED"`).

## An SDK's default HTTP client is not the project's (16 Nov 2026)

Two SDK defaults were found the same day: the `anthropic` and `openai` default clients follow redirects, and a client built without `trust_env=False` reads proxy settings from the environment and, on Windows, from the system. httpx removes `Authorization` on a redirect to another origin, but not a custom key header.
- **Every client that carries a credential or a prompt is built with `follow_redirects=False` and `trust_env=False`,** and a test proves each with a redirect reply and with the proxy variables set.
- **A resolver may pick a newer SDK than the framework was written for.** `uv` chose `anthropic` 2.8 for Pydantic AI 2.59, which raised `TypeError` on every request. Probe a new provider offline on a mock transport before briefing a slice on it.

## A test that fakes an older database must not run today's code on it (27 Nov 2026)

DR1c's update tests faked "one version behind" by deleting the newest `schema_version` row, which
broke as soon as the newest migration created a table (038), and later called today's erasure code
on the downgraded file, which broke when that code started reading migration 040's view.

- **Fake an older schema with `tests/integration/schema_support.downgrade_newest`,** which undoes
  the newest migration's objects for any migration, never by deleting a version row.
- **On a database behind the code, only raw SQL or the code under test may run.** Production never
  runs current code against an older schema (`open_store` refuses a pending upgrade), so a test that
  does is testing a state that cannot happen and breaks with the next migration.

## A decision's status line goes stale when its slices merge (18 Nov 2026)

AD-25 still said "not implemented" three weeks after D5.6a–f were merged and shipped in v1.0.0, so
a plain question ("is it built?") got a wrong first answer from the record that should settle it.
- **When a slice of a decision merges, update that record's Status line and its row in
  `docs/decisions/README.md` in the same commit.** The traceability entry alone is not enough.

# John AI v1.1.0

Release notes for the second checkpoint, 16 November 2026. It is everything on `main` after
v1.0.0 (9 November) plus the work of 15 and 16 November. Dated evidence is in
[delivery/status.md](../delivery/status.md); this page summarises it and never adds to it. What v1 is,
and its long-standing limitations, are in [release-v1.md](release-v1.md) and
[limitations.md](../limitations.md).

## What is new since v1.0.0

- **An optional hosted model (AD-34).** John AI still runs on the local model unless you say
  otherwise. If you store an Anthropic API key (`john onboard claude`) and set
  `PA_MODEL_PROVIDER=anthropic`, every model role calls the Claude API instead, default model
  `claude-haiku-5-5`. The prompts, which hold text from your sources, then go to
  `api.anthropic.com`; setup shows exactly what is sent before it asks. There is no fallback in
  either direction. Decision and limits:
  [decisions/AD-34-opt-in-hosted-inference.md](../decisions/AD-34-opt-in-hosted-inference.md);
  guide: [setup.md](../setup.md), section 4.1.
  - One endpoint, checked on the final request; redirects, proxies, streaming, thinking and
    retries off; text only. The key lives in the Windows Credential Manager and nowhere else.
  - The same 6,144-token input cap and episode budget as the local model, a daily call cap and
    a monthly budget (default 100 US dollars) kept in a usage file, with the worst case of a
    call written before the call.
  - When the provider cannot be used (budget, cap, a 429, no key, a refused key, no credit, a
    damaged usage file, an unknown model, no connection), work waits instead of failing: nothing
    is leased, no try is counted, the status names the reason and you get one sentence that
    says which it is.
  - Evaluation, the probes and the local-model tests refuse the hosted provider.
  - `john probe claude` is the one live check. It says how many calls it makes and the most
    they can cost, asks first (default no), and reports what the usage file counted.
- **No outdated tasks** (9 November): a message about a date that is already over no longer
  becomes a task, an unanswered suggestion expires after a day, and tasks an earlier version made
  from old history are tidied once.
- **Short task handles** (9 November): a task is `#a41b77` in Telegram and in the terminal.
- **Audit fixes** (10 November): the installer without a console, chunk search and sync speed,
  a failing model no longer fails the whole triage backlog, typed failures from the first-party
  MCP tools, seven lookup indexes (migration 035), and a shared event in the week no longer
  taints every chat turn.
- **The terminal** (16 November): a command and its ID stay on one line, one value column per
  screen, one line per onboarding step, hints that name a command the way you type it where you
  are, and a help that lists every probe.
- **Two files are now safe between processes.** The excluded-senders list and the hosted usage
  file are changed under an operating-system lock; the lock that was created and deleted could
  end a writer with an untyped error on Windows and could let two writers in after a crash.

## What works, and on what evidence

- **Offline evidence.** The gate on the release commit is in
  [delivery/status.md](../delivery/status.md), section "v1.1.0". It ran on Rodrigo's Windows
  laptop; hosted CI was not available.
- **Not run on a real model.** Nothing new in this version was run against the local GPU model or
  against the real Claude API. The hosted provider is proven on a scripted transport only: the
  real status shapes for no credit, `retry-after` and an overloaded provider, the estimate
  against an invoice, and answer quality on Claude are unverified.
- The laptop evidence of 8 November (release notes of v1) still stands for what it covered.

## Owner-run steps not yet done

Those of v1 (WhatsApp pairing, the Tavily key, a real calendar write, the public site check)
and, new:

- `john probe claude` with your key: the live proof that every role works on the Claude API.
  It costs at most a few cents on the default model.
- A spend limit in the Anthropic Console. It is the limit that holds; the budget in code is a
  second guard.
- The local chat cases on the laptop after the agenda change of 10 November (new prompt text).

## Known limitations, new in this version

- The daily call cap lives in memory and starts again with the process; the monthly budget does
  not.
- The cap and the budget are shared by everything: a flood in a selected group chat can use the
  day's calls before your own question, and you then read the wait sentence.
- A hosted wait that begins during the second model call of one triage window still fails that
  window.
- A new API key is picked up without a restart only when none was stored; a replaced key needs
  `john run` to be restarted.
- The upgrade from v1.0.0 is one-way (migration 035): back up first
  ([operations.md](../operations.md), "Backup, restore and the deletion manifest").

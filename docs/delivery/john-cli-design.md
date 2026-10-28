# John AI command line: design specification

| | |
|---|---|
| Status | Design for slice D11.2 (`docs/slices/D11.2-john-ai-cli.md`, "Course correction: good UX/UI design"). Implement the screens as drawn; a deviation is a decision you report with the reason. |
| Scope | Presentation of `john` / `pa`: the session, `onboard`, `status`, `doctor`, `logs`, `pairing`, first-run and error output. No new behaviour except where section 8 lists a small seam request. |
| Stack | Python 3.12, Rich 15 only (no prompt_toolkit, no Textual), stdlib `readline` where it exists. Windows Terminal and PowerShell first, Linux second. |
| Example values | All synthetic: owner `owner_demo`, bot `@john_example_bot`, Telegram ID ending `4821`, ID tails such as `3f2a9c`, date Wednesday 28 October 2026, 14:32 Europe/Brussels. |

**How to read the mock-ups.** Every screen is shown twice, at the width stated. The first block
is the colour rendering with style roles written as tags: `[ok]✓[/]` is the text `✓` drawn in the
`ok` style, `[typed]...[/]` is what the user types. The tags are documentation notation only; the
code never builds Rich markup strings from data (section 7). The second block is the plain rendering
(`NO_COLOR`, or any style-free output): the same text with the tags removed. Plain output on a
UTF-8 terminal keeps the Unicode glyphs; a pipe or a legacy console uses the ASCII glyph set
(section 2.2, shown in full for two screens). Lines are never longer than the width stated.

**What was taken from the two references.**

| Reference | Taken | Left out |
|---|---|---|
| Hermes (`colors.py`, `status.py`, `doctor_report.py`, `setup_summary.py`, `banner.py`) | The `NO_COLOR` / `TERM=dumb` / `isatty` colour gate; one heading helper and one aligned `name  marker  text` row helper instead of ad-hoc prints; `check_ok/warn/fail` plus an indented `->` hint line under a failure; a closing summary with the next commands | The ASCII-art logo and caduceus; fixed hex colours (`#FFBF00` gold is unreadable on light terminals); the skin engine; a two-column banner panel listing tools and skills; emoji; prompt_toolkit |
| OpenClaw (`onboard`, `status`, `doctor`, `pairing`, clack prompter) | The shape of the flow (`--flow quickstart\|advanced`, `--non-interactive`, `configure` one part), `pairing list/approve`, human "time ago" strings, redaction of secrets in status output, a progress abstraction for long steps | Random taglines and jokes in the banner, lobster emoji, bordered `Item \| Value` tables for everything, a full-height wizard that redraws the screen |

---

## 1. Principles

Each principle has a check that fails when it is broken. The numbers are used in review comments.

| # | Principle | How it is tested |
|---|---|---|
| P1 | **State first, action last.** The first line after the title is a verdict (`Healthy.`, `3 things need attention.`). Every screen ends in the next action or an explicit "nothing to do". Every problem row (`✗`, `!`, or a required `○`) is followed by a fix line (`→ command`) or `→ Nothing to do: <why>`; in one-line banner rows the fix is inline after the arrow. | Snapshot review. A unit test over the status, doctor and non-interactive views: the number of problem rows equals the number of fix lines. |
| P2 | **One word per thing.** The user-facing word comes from the glossary (section 3.2) in every screen; internal names (obligation, payload, nonce, generation, quarantine, job kind, error categories, `fixture` outside the one onboarding question) appear only with `--verbose`. | A test greps every default-mode snapshot for the forbidden-word list. |
| P3 | **Colour is never the only signal.** Every colour comes with a marker glyph or a word; coloured text is limited to markers, short state words, IDs, commands and the screen title, never a sentence of body text. | The plain snapshots carry the full meaning. A test strips styles and checks that each marker is followed by text. |
| P4 | **It fits.** No line is longer than the width: 80 columns, or 60 in compact layout; nothing wraps in the middle of a table row at 80; no horizontal scrolling at 60. Tables become stacked lists when they cannot fit. | A property test renders every screen at widths 80, 60 and 40 with worst-case values (80-character title, 60-character path, 40-character owner) and asserts `len(line) <= width`. |
| P5 | **Safe by construction.** Content-free by default (counts, IDs, states, times). Secrets are never printed, only masked values. Text that came from a source, a model or a user is sanitised and never read as markup. | Canary tests: a token, a message body, a task title and an unmasked Telegram ID are fed in and must not appear in any default-mode output (titles appear only in the session's `/tasks` and `/why`, section 4a). |
| P6 | **Feedback within 300 ms.** Anything slower shows a spinner with what it is doing; every action ends with a result line (`✓` or `✗`); Ctrl-C leaves a clean terminal and a resume hint, never a traceback. | Tests with a fake slow operation and a fake clock; a test that raises `KeyboardInterrupt` at each onboarding step and checks the output and exit code 130. |
| P7 | **One system.** Every colour, glyph, box and width rule lives in `theme.py` and `render.py`. The same thing looks the same everywhere: an ID is an ID in status, tasks and logs. | A test greps `src/pa/cli/` for colour names, ANSI escapes and glyph literals outside `theme.py`. |
| P8 | **Works without a human.** Piped or redirected output is deterministic plain text with ASCII glyphs and no animation; exit codes carry the result; read-only screens offer `--json`. | The degradation matrix tests (section 6). |

---

## 2. Visual system

### 2.1 Palette

Only the 16 ANSI colour names are used. A terminal theme maps them to colours it has already made
legible on its own background, so one palette works on dark and light terminals. Never used:
hex or 256-colour values, `white`, `black`, `bright_black` (invisible on some Solarized themes),
`blue` (too dark on black), `magenta`. Yellow is the weakest colour on light backgrounds, so it
only ever colours a one-cell marker and short words, never a sentence.

| Role | Rich style | Used for | Why |
|---|---|---|---|
| `accent` | `bold cyan` | The product name, section headings, the session prompt, the spinner | Cyan reads on both dark and light themes; bold keeps it from looking like an ID |
| `ok` | `green` | `✓` markers and the word `ok` | Universal meaning, legible on both |
| `warn` | `yellow` | `!` markers, required `○` (not done yet), the state `needs you` | Marker and word only (see above) |
| `error` | `bold red` | `✗` markers and the word `problem` | Bold keeps red visible on light themes |
| `muted` | `dim` | Secondary text: column headers, labels in key-value blocks, hints, "ago" times, `already done`, the `→` arrow | Relative to the foreground, so it works on any background; unlike `bright_black` it never disappears |
| `id` | `cyan` | IDs (`obl_3f2a9c`), pairing codes, bot handle, masked values | Same hue family as `accent` but not bold: copyable tokens stand out without competing with headings |
| `cmd` | `bold` | A command or key the user should type: `john run`, `/status`, `Ctrl-C` | Bold without colour survives `NO_COLOR` |
| `link` | `underline cyan` | URLs (`https://t.me/...`) | Underline marks it as a link; never wrapped or truncated |
| default | none | Everything else, including all body text | Terminal default foreground |

`NO_COLOR` removes colour only: `bold`, `dim` and `underline` stay, because they are not colour and
they keep the hierarchy. A pipe or a plain test run removes every style. On the legacy Windows console
(no VT) `dim` is not supported, so `muted` degrades to the default style; the hierarchy still holds
through position, markers and words. No italics, no blink, no reverse video anywhere.

### 2.2 Markers and glyphs

One glyph set (`UNICODE`) and one fallback (`ASCII`), both exactly one cell wide per marker so rows
align either way. The ASCII set is used on a pipe, `TERM=dumb`, a legacy console, a non-UTF-8 stream,
and whenever `--ascii` or `JOHN_ASCII=1` is given. `JOHN_UNICODE=1` forces Unicode.

| Name | Unicode | ASCII | Style | Meaning |
|---|---|---|---|---|
| done | `✓` | `+` | `ok` | Finished or healthy. "Already done" is the same marker with a muted `already done` after the title |
| failed | `✗` | `x` | `error` | Failed or broken; always followed by a fix line |
| attention | `!` | `!` | `warn` | Works, but you or John AI should look at it; also "waiting for you" |
| todo | `○` | `o` | `warn` if required, `muted` if optional | Not done yet |
| skipped | `–` | `-` | `muted` | Not checked, not needed, or stopped by choice |
| running | spinner | `\|/-\` | `accent` | In progress (Rich spinner `dots`; `line` in ASCII) |
| fix | `→` | `->` | `muted` arrow, then text | The fix or next action under a row |
| prompt | `›` | `>` | `accent` | The session prompt: `john ›` |
| mask | `•` | `*` | none | Masked digits: `•••••4821` |
| separator | `·` | `\|` | `muted` | Between facts on a title line |
| ellipsis | `…` | `...` | none | Truncation, produced only by `shorten()` so widths stay right |
| box | `╭─╮│╰╯` | `+-+\|+-+` | `muted` border | The single panel style (`rich.box.ROUNDED`, `rich.box.ASCII`) |

Rules: no emoji anywhere (they have two-cell and variation-selector problems on Windows). No
`⚠`, `✔`, `✘`, `►`. A glyph in the Unicode set must be a single cell in Cascadia Mono and
Consolas fallback. Marker colour and word always travel together: a failed row says what failed.

### 2.3 Typography

- **Bold**: section numbers and titles in onboarding (`4/4 Telegram`), the verdict phrase
  (`Healthy.`, `3 things need attention.`), the title of a panel, a command the user must type.
- **Dim**: everything the reader may skip: column headers, key-value labels, "ago" times, `(hidden)`,
  `Try 2 of 3`, `already done`, the `→` arrow, footnotes.
- **Cyan**: IDs, codes and handles; **bold cyan**: headings and the prompt.
- Sentence case everywhere. No ALL CAPS, no Title Case, no trailing full stop on fragments in rows
  and tables, full stops on sentences. No exclamation marks. No em dashes (they are clutter and have
  no ASCII form): use a colon, comma or full stop.

### 2.4 Structure: headings, rows, tables, panels, spacing

```
<Title line>                      accent title, muted facts after a middle dot
<blank>
<Verdict line>                    marker + bold verdict + the one next action
<blank>
Heading                           accent, column 0
  ✓ Label   detail                row: indent 2, marker, label, detail
      → fix or next action        fix line: indent 6 (marker column + 4)
Heading
  ...
```

- **Indent unit is 2 spaces.** Headings at column 0; rows and prose under them at 2; fix lines at 6;
  fix continuation lines at 8. No tabs. No trailing whitespace.
- **Blank lines**: exactly one between blocks; none inside a block; a screen never starts or ends with
  a blank line (the shell prompt, or the session prompt, provides the space). In the session, one
  blank line separates a result from the next prompt.
- **Rows** (`Ui.row`): `indent + marker + space + label padded + space + detail`. The label column is
  the longest label in the screen plus one space, capped at 18, so blocks line up.
  If the row would be wider than the width, the detail moves to the next line at indent 6 (see the
  60-column mock-ups).
- **Tables** (`Ui.table`): no borders, no rules. Header row in `muted`, two spaces between columns,
  indent 2. Exactly one flexible column (the last), which is truncated with `…` when needed.
  Counts and durations are right-aligned. IDs and times are never truncated.
- **Panels** (`Ui.panel`): `rich.box.ROUNDED`, muted border, title left-aligned in bold, padding
  `(0, 1)`, width `min(W - 2, 64)`. Used for exactly two things: the pairing card in onboarding and
  the approval card before `/approve`. Everything else is headings and rows. Never a panel inside a panel.
- **No rules, banners or art.** The title line is the banner.
- **Fix lines**: under a row at indent 6; under a standalone error or verdict at indent 2. `→ ` followed by one command in `cmd` style or one sentence. Several commands to
  run in order go on consecutive fix lines (see the doctor mock-up), one per line so they can be
  copied. A self-healing problem says `→ Nothing to do: John AI retries on its own.`

### 2.5 Width rules

- Content width `W = min(terminal columns, 80)`; on the legacy Windows console `min(columns - 1, 80)`
  (writing the last column inserts a blank line there); never less than 40. A wide terminal does not
  produce wider output.
- **Full layout** when `W >= 72`, designed at 80. **Compact layout** when `W < 72`, designed at 60:
  tables become stacked lists (ID, state and due on one line, the title on the next at indent 4),
  detail text moves under its label, section prose wraps at `W` with a hanging indent.
- Wrapping is done by `Ui.para` / `textwrap` on words. Long paths are shortened in the middle
  (`C:\Users\demo\…\pa.db`) with `shorten_path()`; the full path is printed once, unshortened, by
  `--verbose` and by any fix line that needs it. Long titles are cut at the end with `…`. URLs and
  commands are never cut or wrapped: a line holding one may be the widest line (a 46-character
  `t.me` link still fits at 60 columns).

### 2.6 Values: IDs, times, counts, masked values

| Kind | Rule | Example |
|---|---|---|
| Task, approval, job and evidence IDs | Shown as prefix plus the first 6 hex characters (`short_id`), style `id`; if two shown IDs share those 6 characters, both grow until unique. The session and the CLI verbs accept any unique prefix of at least 4 hex characters and resolve it to the full ID before building the owner command; `--verbose` prints the full ID. | `obl_3f2a9c`, `act_5d19e0`, `job_8c1f2a`, `evt_9a1c33` |
| Sources | Their product names, never connection IDs (`--verbose` adds the ID) | `Gmail`, `Google Calendar`, `Telegram` |
| Telegram account | Always masked: five bullets and at most the last 4 digits, fewer for short IDs (never more than 40% of the digits); never the chat ID, never a username | `•••••4821` |
| Bot | `@` plus username, style `id` | `@john_example_bot` |
| Secrets (token, OAuth, nonce) | Never printed. The hidden-input prompt says `(hidden)`; after entry the screen says what happened (`Saved for @john_example_bot`), never how long the secret was. | |
| Pairing codes | The onboarding code is printed in full once, inside the pairing card, and is never logged. `pairing list` shows the short request codes the bot gave out, because `approve <code>` needs them; they are only useful on this computer and expire after 1 hour. | `K7Q2M9XD4T`; list: `K7Q2M9` |
| Times (display) | Europe/Brussels. `today 14:41`, `tomorrow 09:00`, `Thu 24 Dec`, `Fri 6 Nov 09:00`; year only when not the current year (`Thu 24 Dec 2027`). A date-only due stays date-only. An uncertain due adds `(uncertain)`. The zone abbreviation (`CET`/`CEST`) is added only inside the repeated hour of a clock change (25 Oct 2026, 02:00 to 03:00), where `local_time()` is already the rule. Full `2026-12-24 18:00 CET` form in `--verbose` and in `/why`. | `Thu 24 Dec`, `today 14:41` |
| Relative times | `just now`, `12 s ago`, `6 min ago`, `3 h ago`, `2 d ago`; beyond 14 days an absolute date. Future: `in 9 min`, `in 56 min`, `in 2 h`. Countdown: `4:52`. | `last tick 12 s ago` |
| Clock times in logs | `14:13:02`, local, no zone; the header says "times Europe/Brussels" | |
| Counts | Digits; a count of 0 is `none` or `no` in a sentence and `0` in a table; singular and plural through `plural(n, "task")` | `2 open tasks`, `1 approval`, `none waiting` |
| Versions and model names | As is, no style | `pa-qwen3.5-4b:8k`, `3.12.13` |

---

## 3. Voice and copy

### 3.1 Tone

- **Calm and specific.** Say what is true, with the real value (path, owner, bot name), then what to do.
  No filler ("Please note", "Successfully"), no apologies, no jokes, no exclamation marks, no emoji.
- **Second person for the owner, "John AI" for the assistant, never "I" or "we".** "Open this link",
  "John AI is running", "Your tasks". The tool does not talk about itself in the first person.
  The product is "John AI" and this program is the "John AI CLI"; only the command is `john`, and
  internal names (`john.accent`, `john-cli`) keep the short form because no person reads them.
- **Active voice, present tense, short sentences** (under about 18 words). Sentence case. A fragment in
  a row has no full stop; a sentence has one.
- **One idea per line, no walls of text.** At most three lines of prose before a prompt or a result.
- **Honest about uncertainty.** "Sent, but there is no confirmation" is never rounded up to "sent". A
  date that is unclear says so.
- **Next step with the real command**, in the form the user can paste: `john onboard telegram`, with
  `uv run ` in front only when `john` is not on the PATH (`cmd()` decides once, section 7).
- Internal names stay out of default output (principle P2). `--verbose` appends them in muted
  parentheses at the end of the line or on a following muted line.

### 3.2 Glossary

| User-facing word | Meaning | Internal name (only with `--verbose`) |
|---|---|---|
| task | Something John AI noticed that you need to do or follow up | obligation in an open state (`active`, `waiting_user`, `waiting_external`, `blocked`) |
| suggestion, suggested task | A task John AI noticed but you have not accepted yet | obligation in `proposed` (Telegram text still says "proposed" / "invitation"; align it in a follow-up) |
| `open`, `needs you`, `waiting`, `blocked` | Task states | `active`, `waiting_user`, `waiting_external`, `blocked` |
| approval | An action John AI wants to take that needs your yes | action in `awaiting_approval` |
| approval code | The one-use code and hash line that `/approve` takes | nonce + payload hash |
| action | Something John AI does for you: send a message, add a calendar entry | `ActionProposal` / action |
| `sent`, `not sent`, `sent, never confirmed` | What happened to an approved action | `confirmed`, `known_not_sent`, `unknown` |
| source | Something John AI reads: Gmail, Google Calendar (WhatsApp later). Telegram is not a source; it is "Telegram" or "your Telegram chat" | connection / provider |
| read, last read | A pass over a source | sync, last publication |
| unreadable items | Items John AI could not parse and set aside | quarantined revisions |
| paused, resumed, disconnected | Source states | `paused`, `active`, `revoked` / `forgotten` |
| John AI is running | The background process is up | `pa run` supervisor holding the instance lock |
| last tick | When the background process last reported | run-status `updated_at` |
| queued work | Work waiting for John AI's attention | pending and leased jobs |
| owner name | The name John AI knows you by on this computer | `PA_RUN_OWNER` / `OwnerId` |
| personal mode, demo mode | Real accounts / synthetic data. The word `fixture` appears only in the onboarding question text, which is test-pinned | `RuntimeMode.PERSONAL` / `FIXTURE` |
| your data, database | The local John AI database for you | instance, `pa.db` |
| step | One part of `john onboard` | section |
| pairing, paired | Telling John AI which Telegram account is you | owner binding |
| health check | `john doctor` | doctor |
| model | The local language model | agent model on Ollama; "loaded" = resident |
| search | Finding things in your mail and notes | retrieval index; `exact words only` = lexical (degraded `index_missing_personal`) |
| evidence | The messages that led to a task | source events |
| next step | What John AI will do or wait for next | next action |

### 3.3 Error and problem pattern

Every error and problem has up to three parts, in this order:

```
✗ What happened, in one sentence, naming the real thing.
  Why, if known, in one sentence.                       (muted)
  → The exact command or physical action to take.
```

Under a row the same three parts become the row text and a fix line (`→ ...`). The "why" is omitted
when it would be a guess. Rules: no raw exception text, no category names, no stack traces; never echo
a secret or message text; the "do" is always a command or a concrete physical step, never "try again
later" alone. Standalone errors (not under a row) look like this:

Colour (80 columns; tags name the style role):

```text
[error]✗[/] Telegram does not answer.
  [muted]This computer has no connection, or Telegram is down.[/]
  [muted]→[/] Check your connection, then run [cmd]john onboard telegram[/]
```

Plain (`NO_COLOR` or no styles, 80 columns):

```text
✗ Telegram does not answer.
  This computer has no connection, or Telegram is down.
  → Check your connection, then run john onboard telegram
```


Typed error categories (`AGENTS.md`) map to default copy; callers add the specifics. `--verbose` adds
`(category: stale_revision)` in muted text.

| Category | What happened (default) | Do |
|---|---|---|
| `invalid_input` | That is not valid: say the rule ("Use 3 to 40 characters: lower-case letters, digits and underscores.") | Retype per the rule |
| `ambiguous` | More than one thing matches `obl_3f`. | Type more characters, or list them with `/tasks` |
| `stale_revision` | That changed while you were deciding, so nothing was changed. | Look again: `/tasks` or `john status` |
| `permission_denied` | John AI cannot do that: give the reason in words (source disconnected, not your account, blocked by policy). | The one fix, or "this is by design" |
| `approval_expired` | That approval ran out of time (10 minutes). | `/reissue <approval>` for a new code |
| `source_unavailable` | John AI cannot reach Gmail / Telegram / Ollama. | Check the connection or start the app; John AI retries on its own |
| `rate_limited` | Google is limiting requests. | Nothing to do: John AI retries |
| `budget_exhausted` | John AI used its work budget for this item. | `john logs` shows what it did; it tries again at the next change |
| `known_not_sent` | Not sent. Nothing left this computer. | Fix the cause, then approve again |
| `unknown_after_dispatch` | Sent, but there is no confirmation. John AI will not send it again. | Check the result yourself, then `john why <task>` |
| `verifier_failed` | John AI could not confirm the result. | Check it by hand |

An unexpected exception is never printed as a traceback:
`✗ Something unexpected went wrong (ValueError in pa.cli.render). No details are printed, to keep your data private.`
and `→ Run it again with --verbose for the error type and place.` Exit code 1.

### 3.4 Today's output rewritten

Left: what the code prints today (from `src/pa/app.py`, `channel/commands.py`, `channel/cli.py`,
the D3.18 `onboard.py`). Right: the new copy (plain rendering, markers in Unicode).

| # | Today | New |
|---|---|---|
| 1 | `no database at that path; nothing was created` | `✗ No John AI data at C:\Users\demo\AppData\Local\personal-assistant-agent\pa.db. Nothing was created.` then `→ john onboard` |
| 2 | `pa run: set PA_RUN_OWNER or pass --owner` | `✗ John AI does not know who you are yet.` then `→ john onboard settings` |
| 3 | `pa run is active; it will sync on its own` | `! John AI is already running, so it reads your sources on its own.` then `→ To run a pass by hand, stop it first: Ctrl-C in its window.` |
| 4 | `pa run started; Ctrl-C or SIGTERM stops it` and `pa run stopped` | `✓ John AI is running. Press Ctrl-C to stop it.` and `✓ John AI stopped.` |
| 5 | `Status (personal mode)` / `Runtime: not running (stale: last recorded healthy at 2026-10-28 09:12 CET)` | `○ John AI  not running, last seen 09:12 today` then `→ john run` |
| 6 | `- con_gmail: active, generation 3, last publication 2026-10-28 14:25 CET, sync failing (rate_limited x3)` | `! Gmail  Google is limiting requests (3 tries in a row)` then `→ Nothing to do: John AI retries on its own.` |
| 7 | `Jobs: 3 pending, 1 leased` / `Open obligations: 2` / `Actions: 1 awaiting approval, 0 unknown, 2 expired` | `Tasks`: `✓ Open  2`, `! Approvals  1 waiting for you` (queued work only with `--verbose`: `3 queued, 1 running`). Expired approvals: `2 expired without an answer` in muted text |
| 8 | `Open tasks (2):` / `obl_... [active] Renew library card - due by 2026-11-06 09:00 CET` | The table in 4a: `obl_81c0de  open  Fri 6 Nov 09:00  Renew library card` |
| 9 | `Proposed (1), waiting for you: /accept <id> keeps one, /dismiss <id> drops it:` | `Suggested by John AI (1)` then `Keep it with /accept obl_a41b77 or drop it with /dismiss obl_a41b77.` |
| 10 | `Accepted obl_...; it is now an open task.` | `✓ Accepted obl_a41b77. It is now one of your tasks.` |
| 11 | `Dismissed obl_...; it will not be tracked.` | `✓ Dismissed obl_a41b77. John AI will not track it.` |
| 12 | `obl_... is active, not waiting for a decision; nothing changed.` | `– obl_3f2a9c is already one of your tasks. Nothing changed.` |
| 13 | `No task with that ID. Send /tasks to see yours.` (was `Obligation not found.`) | `✗ No task with that ID.` then `→ /tasks lists yours.` |
| 14 | `Command recognised; not available yet.` | `! /correct is not available in this session yet.` |
| 15 | `That task changed in the meantime, so nothing was changed. Send /tasks to see it as it is now, then try again.` (the terminal's refusal carries it after `stale_revision:`) | `✗ That task changed while you were deciding, so nothing was changed.` then `→ /tasks shows it as it is now.` |
| 16 | `permission_denied: connection is revoked` | `✗ Gmail was disconnected, so it cannot be paused or resumed.` then `→ john onboard google` |
| 17 | `the one-use nonce is not stored; use the approval request already sent to the control chat, or run pa reissue act_... for a new approve line` | `! The approval code for act_5d19e0 is not stored on this computer.` then `→ Use the request John AI sent to Telegram, or get a new code: /reissue act_5d19e0` |
| 18 | `[fail] storage: ...` and `1 failing check(s)` / `environment ready` | `✗ Disk encryption  Not verified for the data folder` + fix line; `✗ 2 problems. Fix the first one, then run john doctor again.` / `✓ Everything checks out.` |
| 19 | `The stored token was rejected by Telegram: it was revoked or replaced.` then `Replace it with a new token? [Y/n]` | `✗ Telegram no longer accepts the saved bot token. It was revoked or replaced.` then the prompt `Replace it with a new token? [Y/n]` |
| 20 | `Telegram rejected that token: it was revoked or mistyped. Copy it again from @BotFather. Try 1 of 3.` | `✗ Bot token  Telegram rejected that token. It was revoked or mistyped.` then `→ Copy it again from @BotFather (/mybots, API Token). Try 1 of 3.` |
| 21 | `Stopped. Nothing is half-written; run uv run pa onboard again to continue.` | `– Stopped. Nothing is half-done.` / `Done so far: Settings, Checks, Your data, Bot token.` / `→ john onboard continues at Telegram pairing (with a new code).` |
| 22 | `John AI isn't set up yet. Run: uv run pa onboard` | `John AI isn't set up yet.` + two lines of why + `Run  john onboard` (screen 4h) |
| 23 | `Mode: FIXTURE (synthetic data; your accounts will not be used). Set PA_MODE=personal in .env to use your own accounts.` | `! Demo mode. John AI uses synthetic data and none of your accounts.` then `→ To use your own accounts, set PA_MODE=personal in <the real .env path>` |
| 24 | `the control chat accepts commands only (/status, /tasks, ...)` (router refusal) | `! Unknown command /taks. Did you mean /tasks?` (session), or `Type /help to see the commands.` |
| 25 | `Paused con_gmail; generation 3. Queued jobs for it were cancelled and open sync batches abandoned.` | `✓ Paused Gmail. John AI stops reading it and drops its queued work. /resume gmail starts it again.` |

Rewording of the replies produced by `OwnerCommandHandler` is done in the CLI voice layer
(section 7, `voice.py`), keyed on the command John AI sent and the `CommandResult`/exception it got back.
The Telegram reply texts stay as they are; aligning them is a follow-up.

---

## 4. Screens

Common to all screens: the program name in hints follows how John AI was started (`john` or `pa`);
`cmd()` adds `uv run ` when the program is not on the PATH. Inside the session, hints for commands
that exist as slash commands use the slash form (`/tasks`), everything else the shell form
(`john run`). The mock-ups use `john` and the slash form where the screen is inside the session.

### 4a. `john`: the session

**Banner.** Title line, three status rows, one hint line, prompt. It reads the database only (run
view, counts); it never asks Ollama or Telegram, so it appears in under 300 ms.

Rows (always in this order, a row is left out when it has nothing to say):

| Row | Healthy | Needs a look |
|---|---|---|
| Run state | `✓ John AI is running` + muted `last tick 12 s ago` | `○ John AI is not running` + `start it in another window: john run` |
| Tasks | `✓ 2 open tasks` + muted `1 suggestion to review` (or `no open tasks`) | none (suggestions are information here) |
| Waiting for you | left out | `! 1 approval waiting` + `→ /inbox`; `! 1 action sent, never confirmed` + `→ /inbox` |

Demo mode replaces the first line with `John AI · demo mode · owner_demo` and `demo mode` in `warn`.
The hint line says `Tab completes commands and IDs.` only when `readline` is available.

**Prompt.** `john › ` in `accent` (ASCII: `john > `). With `readline` the ANSI codes in the prompt are
wrapped in `\001` and `\002` so editing and history redraw keep the cursor in the right place.

**The transcript.** One session from the banner to `/quit`: `/help`, `/tasks`, a mistyped command, free text.

Colour (80 columns; tags name the style role):

```text
[accent]John AI[/] [muted]· personal mode · owner_demo[/]

  [ok]✓[/] John AI is running     [muted]last tick 12 s ago[/]
  [ok]✓[/] 2 open tasks        [muted]1 suggestion to review[/]
  [warn]![/] 1 approval waiting  [muted]→[/] [cmd]/inbox[/]

Type [cmd]/help[/] for commands, [cmd]/quit[/] to leave. Tab completes commands and IDs.

[accent]john ›[/] [typed]/help[/]
[accent]What is happening[/]
  [cmd]/status[/]              How John AI is doing: run state, model, sources
  [cmd]/tasks[/]               Your open tasks and John AI's suggestions
  [cmd]/why[/] [muted]<task>[/]          Why a task exists: evidence and next step
  [cmd]/inbox[/]               Approvals waiting for you
[accent]Decide[/]
  [cmd]/accept[/] [muted]<task>[/]       Keep a suggested task
  [cmd]/dismiss[/] [muted]<task>[/]      Drop a suggestion
  [cmd]/approve[/] [muted]<approval>[/]  Approve an action, after you have seen it
  [cmd]/deny[/] [muted]<approval>[/]     Refuse an action
  [cmd]/reissue[/] [muted]<approval>[/]  New approval code when the old one is lost
[accent]Teach and control[/]
  [cmd]/correct[/] [muted]<text>[/]      Tell John AI something it got wrong
  [cmd]/pause[/] [muted]<source>[/]      Stop reading a source, for example gmail
  [cmd]/resume[/] [muted]<source>[/]     Start reading it again
[accent]This session[/]
  [cmd]/help[/] [muted][command][/]      This list, or details for one command
  [cmd]/clear[/]               Clear the screen
  [cmd]/quit[/]                Leave (Ctrl-D works too)

[accent]john ›[/] [typed]/tasks[/]
[accent]Your tasks[/] (2)
  [muted]ID[/]          [muted]State[/]      [muted]Due[/]              [muted]Task[/]
  [id]obl_3f2a9c[/]  [warn]needs you[/]  Thu 24 Dec       Book flights for Christmas
  [id]obl_81c0de[/]  open       Fri 6 Nov 09:00  Renew library card

[accent]Suggested by John AI[/] (1)
  [muted]ID[/]          [muted]Due[/]              [muted]Task[/]
  [id]obl_a41b77[/]  Sat 7 Nov        Return the borrowed drill

  Keep it with [cmd]/accept obl_a41b77[/] or drop it with [cmd]/dismiss obl_a41b77[/].

[accent]john ›[/] [typed]/taks[/]
[warn]![/] Unknown command [cmd]/taks[/]. Did you mean [cmd]/tasks[/]?

[accent]john ›[/] [typed]book me a flight[/]
[muted]–[/] John AI only understands commands for now. Type [cmd]/help[/] to see them.

[accent]john ›[/] [typed]/quit[/]
```

Plain (`NO_COLOR` or no styles, 80 columns):

```text
John AI · personal mode · owner_demo

  ✓ John AI is running     last tick 12 s ago
  ✓ 2 open tasks        1 suggestion to review
  ! 1 approval waiting  → /inbox

Type /help for commands, /quit to leave. Tab completes commands and IDs.

john › /help
What is happening
  /status              How John AI is doing: run state, model, sources
  /tasks               Your open tasks and John AI's suggestions
  /why <task>          Why a task exists: evidence and next step
  /inbox               Approvals waiting for you
Decide
  /accept <task>       Keep a suggested task
  /dismiss <task>      Drop a suggestion
  /approve <approval>  Approve an action, after you have seen it
  /deny <approval>     Refuse an action
  /reissue <approval>  New approval code when the old one is lost
Teach and control
  /correct <text>      Tell John AI something it got wrong
  /pause <source>      Stop reading a source, for example gmail
  /resume <source>     Start reading it again
This session
  /help [command]      This list, or details for one command
  /clear               Clear the screen
  /quit                Leave (Ctrl-D works too)

john › /tasks
Your tasks (2)
  ID          State      Due              Task
  obl_3f2a9c  needs you  Thu 24 Dec       Book flights for Christmas
  obl_81c0de  open       Fri 6 Nov 09:00  Renew library card

Suggested by John AI (1)
  ID          Due              Task
  obl_a41b77  Sat 7 Nov        Return the borrowed drill

  Keep it with /accept obl_a41b77 or drop it with /dismiss obl_a41b77.

john › /taks
! Unknown command /taks. Did you mean /tasks?

john › book me a flight
– John AI only understands commands for now. Type /help to see them.

john › /quit
```


**`/tasks` rules.**

- Sorted by due date, soonest first, undated last; at most 10 open and 5 suggested (as `commands.py`),
  then `+3 more` and the muted hint `john tasks --all` lists every task.
- States show the user-facing word; `needs you` is `warn`, `blocked` is `warn`, `open` and `waiting` are default.
- The **title** is task content. It is shown in the session's `/tasks` and `/why` (this is the owner's
  own terminal) unless `PA_TELEGRAM_MINIMAL_REPLIES` is on, in which case the column shows `hidden`
  and one muted line says `Titles are hidden by PA_TELEGRAM_MINIMAL_REPLIES.` Titles never appear in the
  banner, `status`, `logs`, `pairing` or any error. Titles go through `safe_text()` (control and bidi
  characters removed) and are rendered as plain text, never as markup.
- Empty: `No open tasks yet. John AI adds one when it notices something you need to do.`
- Footnote only when a time is shown that could be misread: none by default (times are Europe/Brussels everywhere).
- At 60 columns the table becomes a stacked list:

Colour (60 columns; tags name the style role):

```text
[accent]Your tasks[/] (2)
  [id]obl_3f2a9c[/]  [warn]needs you[/]  Thu 24 Dec
    Book flights for Christmas
  [id]obl_81c0de[/]  open       Fri 6 Nov 09:00
    Renew library card

[accent]Suggested by John AI[/] (1)
  [id]obl_a41b77[/]  Sat 7 Nov
    Return the borrowed drill

  [cmd]/accept obl_a41b77[/] keeps it, [cmd]/dismiss obl_a41b77[/] drops it.
```

Plain (`NO_COLOR` or no styles, 60 columns):

```text
Your tasks (2)
  obl_3f2a9c  needs you  Thu 24 Dec
    Book flights for Christmas
  obl_81c0de  open       Fri 6 Nov 09:00
    Renew library card

Suggested by John AI (1)
  obl_a41b77  Sat 7 Nov
    Return the borrowed drill

  /accept obl_a41b77 keeps it, /dismiss obl_a41b77 drops it.
```


**Commands that take an ID.** `/why`, `/accept`, `/dismiss`, `/approve`, `/deny`, `/reissue`,
`/pause`, `/resume` accept: a full ID, a short ID, any unique prefix of 4 or more hex characters, and
for `/pause` and `/resume` a source name (`gmail`, `calendar`). Called without an argument they show a
numbered pick (1 to 9) of the candidates; Enter cancels:

```text
john › /accept
  1  obl_a41b77  Sat 7 Nov  Return the borrowed drill
Which one? [1, Enter to cancel]: 1
✓ Accepted obl_a41b77. It is now one of your tasks.
```

An ambiguous prefix: `✗ More than one task starts with obl_3f.` then `→ /tasks shows them; type more characters.`
This is also the Windows story for tab completion, which `readline` does not provide there.

**Unknown commands.** `difflib.get_close_matches(word, commands, n=1, cutoff=0.6)`; with a match:
`! Unknown command /taks. Did you mean /tasks?`; without: `! Unknown command /foo. /help lists the commands.`
A unique prefix of a **read-only** command runs it (`/ta` runs `/tasks`, `/st` is ambiguous so it
suggests); mutating commands (`/accept /dismiss /approve /deny /reissue /correct /pause /resume`)
always need the full name. Free text (anything not starting with `/`) gets the muted line shown above
and nothing else; it is never sent to a model.

**`/why`, `/inbox` and `/approve`.** `/approve <approval>` never approves blindly: it shows the action
(panel), valid-until time and asks `[y/N]` with No as the default. It uses the stored approve line when
the inbox can verify it and says `/reissue` when it cannot. The three-value form
`/approve <id> <hash> <nonce>` still works and also asks for the same confirmation unless the
line is piped in non-interactively. Evidence is shown as counts and dates; quoted text only when minimal replies are off.

Colour (80 columns; tags name the style role):

```text
[accent]john ›[/] [typed]/why obl_3f2a9c[/]
[accent]Task[/] [id]obl_3f2a9c[/]  [warn]needs you[/]
  [muted]Title      [/] Book flights for Christmas
  [muted]Due        [/] Thu 24 Dec
  [muted]Evidence   [/] 2 messages, first seen Fri 23 Oct 18:04
  [muted]Next step  [/] Choose one of the 3 flight options
  [muted]Waiting on [/] 1 approval, [id]act_5d19e0[/]

[accent]john ›[/] [typed]/inbox[/]
[accent]Waiting for your approval[/] (1)
  [id]act_5d19e0[/]  Reply to the school office: confirm Thursday pickup
              [muted]valid until today 14:41 (in 9 min)[/]

  Look at it with [cmd]/approve act_5d19e0[/], or refuse it with [cmd]/deny act_5d19e0[/].

[accent]john ›[/] [typed]/approve act_5d19e0[/]
  [muted]╭─ [/][bold]Approve this action?[/][muted] ─────────────────────────────────────╮[/]
  [muted]│[/] [id]act_5d19e0[/]  [muted]valid until today 14:41[/]                        [muted]│[/]
  [muted]│[/] Reply to the school office: confirm Thursday pickup        [muted]│[/]
  [muted]╰────────────────────────────────────────────────────────────╯[/]
  Approve it? [muted][y/N][/]: [typed]y[/]
[ok]✓[/] Approved [id]act_5d19e0[/]. It is ready to send.
```

Plain (`NO_COLOR` or no styles, 80 columns):

```text
john › /why obl_3f2a9c
Task obl_3f2a9c  needs you
  Title       Book flights for Christmas
  Due         Thu 24 Dec
  Evidence    2 messages, first seen Fri 23 Oct 18:04
  Next step   Choose one of the 3 flight options
  Waiting on  1 approval, act_5d19e0

john › /inbox
Waiting for your approval (1)
  act_5d19e0  Reply to the school office: confirm Thursday pickup
              valid until today 14:41 (in 9 min)

  Look at it with /approve act_5d19e0, or refuse it with /deny act_5d19e0.

john › /approve act_5d19e0
  ╭─ Approve this action? ─────────────────────────────────────╮
  │ act_5d19e0  valid until today 14:41                        │
  │ Reply to the school office: confirm Thursday pickup        │
  ╰────────────────────────────────────────────────────────────╯
  Approve it? [y/N]: y
✓ Approved act_5d19e0. It is ready to send.
```


**Demo mode** (any screen with a title line): the title says `demo mode` and `status` adds this
block under the verdict:

Colour (80 columns; tags name the style role):

```text
[accent]John AI[/] [muted]· demo mode · owner_demo[/]

[warn]![/] [bold]Demo mode.[/] John AI uses synthetic data and none of your accounts.
  [muted]→[/] To use your own accounts, set PA_MODE=personal in C:\Users\demo\john\.env
```

Plain (`NO_COLOR` or no styles, 80 columns):

```text
John AI · demo mode · owner_demo

! Demo mode. John AI uses synthetic data and none of your accounts.
  → To use your own accounts, set PA_MODE=personal in C:\Users\demo\john\.env
```


### 4b. `john onboard`: the full happy path

**Flows.** `john onboard` (= `--flow quickstart`): Settings, Checks, Your data, Telegram, then the
summary. `--flow advanced` adds Model and Google before the summary. A single section can be run
alone (`john onboard telegram`). Step numbers count the selected sections (`1/4`); the summary is not
a numbered step.

**Opening.** Three lines: title, how long and what leaves the computer, how to stop and resume. When a
`.env` already exists the title carries the mode and owner (`John AI setup · personal mode · owner_demo`) and
the second line becomes `Picking up where you left off: 3 of 4 steps are done.` When there is no `.env`
the mode is announced by the Settings result row (the first line of the run must state the mode, D3.18 rule 6).
Demo mode adds the `! Demo mode.` line of 4a under the title.

**Section rule (merge).** A section that produces exactly one result and no questions or notes is
shown on one line, marker first: `✓ 2/4 Checks     Python, ...`. A section with questions, notes or
several results shows a heading (`4/4 Telegram`, bold, no marker) and indented result rows. A section
already done is one line with muted `already done`. The first output of a section is the spinner line
(`⠋ 2/4 Checks  Checking this computer`), replaced in place by the result on a terminal; a pipe only
gets the result line.

**Step names and copy.** The Rich console receives `step(name, state, detail)` from D3.18. A name is
either a section (`telegram`) or `<section>: <step>` (`telegram: token`). Titles and wording:

| Name | Title | START | DONE | already done |
|---|---|---|---|---|
| `settings` | Settings | (heading) | `Wrote .env: personal mode, owner owner_demo` | `personal mode, owner_demo` |
| `doctor` | Checks | `Checking this computer` | `Python, time zones, SQLite, secrets and storage are fine` | |
| `instance` | Your data | `Creating your database` | `Created the database for owner_demo` + muted path line | `pa.db for owner_demo` |
| `telegram: token` | Bot token | | `Saved for @john_example_bot` | `already saved  @john_example_bot answers` |
| `telegram: webhook` | Webhook | `Checking for a webhook` | `None set` or `Removed. A webhook would have blocked John AI from reading your messages.` | |
| `telegram: pairing` | Pairing | `Waiting for you in Telegram` | `Paired with •••••4821. Only this account can control John AI.` | `Paired with •••••4821` |
| `telegram: connection` | Connection | `Registering Telegram` | `Telegram connected` | `Telegram is connected` |
| `telegram: setup message` | Test message | `Sending a test message` | `Sent to your Telegram chat` | `Already sent` |
| `model` | Model | `Asking Ollama` | `pa-qwen3.5-4b:8k is ready` | |
| `google` | Google | | `Gmail and Google Calendar connected` | |

**Questions are pinned.** The exact question strings of D3.18 do not change (`Owner name`,
`Use your real accounts (personal) or a safe demo (fixture)?`, `Bot token`); a test asserts the list.
The console adds the default in muted brackets and the colon.

Colour (80 columns; tags name the style role):

```text
[accent]John AI setup[/]
Takes about 3 minutes. Nothing leaves this computer except calls to Telegram.
Stop any time with Ctrl-C. Run [cmd]john onboard[/] again to continue where you stopped.

[bold]1/4 Settings[/]
  There is no .env file yet. It will hold only your owner name and mode.
  Owner name [muted][owner_demo][/]:
  Use your real accounts (personal) or a safe demo (fixture)? [muted][personal][/]:
  [ok]✓[/] Settings file  Wrote .env: personal mode, owner owner_demo
[ok]✓[/] [bold]2/4 Checks[/]     Python, time zones, SQLite, secrets and storage are fine
[ok]✓[/] [bold]3/4 Your data[/]  Created the database for owner_demo
                 [muted]C:\Users\demo\AppData\Local\personal-assistant-agent\pa.db[/]
[bold]4/4 Telegram[/]
  Create a bot in Telegram: message [id]@BotFather[/], send [cmd]/newbot[/] and follow the
  steps. Then paste the token it gives you. Typing is hidden and the token is
  stored only in the Windows Credential Manager.
  Bot token [muted](hidden)[/]:
  [ok]✓[/] Bot token      Saved for [id]@john_example_bot[/]
  [ok]✓[/] Webhook        None set
  Open this link on the device where you use Telegram, then press Start:
  [muted]╭─ [/][bold]Pair your Telegram account[/][muted] ───────────────────────────────╮[/]
  [muted]│[/] [link]https://t.me/john_example_bot?start=K7Q2M9XD4T[/]             [muted]│[/]
  [muted]│[/] No link? Send [cmd]/pair K7Q2M9XD4T[/] to [id]@john_example_bot[/]        [muted]│[/]
  [muted]│[/] [muted]The code works once and expires in 5 minutes.[/]              [muted]│[/]
  [muted]╰────────────────────────────────────────────────────────────╯[/]
  [ok]✓[/] Pairing        Paired with [id]•••••4821[/]. Only this account can control John AI.
  [ok]✓[/] Connection     Telegram connected
  [ok]✓[/] Test message   Sent to your Telegram chat

[ok]✓[/] [bold]You are set up.[/]

  [ok]✓[/] Settings   personal mode, owner_demo
  [ok]✓[/] Checks     Python, time zones, SQLite, secrets, storage
  [ok]✓[/] Your data  pa.db for owner_demo
  [ok]✓[/] Telegram   [id]@john_example_bot[/] paired with •••••4821
  [ok]✓[/] Model      pa-qwen3.5-4b:8k is ready
  [muted]○[/] Google     [muted]not connected (optional): john onboard google[/]

[accent]Next[/]
  1  Start John AI:   [cmd]john run[/]
  2  Then send [cmd]/status[/] to [id]@john_example_bot[/] in Telegram.
```

Plain (`NO_COLOR` or no styles, 80 columns):

```text
John AI setup
Takes about 3 minutes. Nothing leaves this computer except calls to Telegram.
Stop any time with Ctrl-C. Run john onboard again to continue where you stopped.

1/4 Settings
  There is no .env file yet. It will hold only your owner name and mode.
  Owner name [owner_demo]:
  Use your real accounts (personal) or a safe demo (fixture)? [personal]:
  ✓ Settings file  Wrote .env: personal mode, owner owner_demo
✓ 2/4 Checks     Python, time zones, SQLite, secrets and storage are fine
✓ 3/4 Your data  Created the database for owner_demo
                 C:\Users\demo\AppData\Local\personal-assistant-agent\pa.db
4/4 Telegram
  Create a bot in Telegram: message @BotFather, send /newbot and follow the
  steps. Then paste the token it gives you. Typing is hidden and the token is
  stored only in the Windows Credential Manager.
  Bot token (hidden):
  ✓ Bot token      Saved for @john_example_bot
  ✓ Webhook        None set
  Open this link on the device where you use Telegram, then press Start:
  ╭─ Pair your Telegram account ───────────────────────────────╮
  │ https://t.me/john_example_bot?start=K7Q2M9XD4T             │
  │ No link? Send /pair K7Q2M9XD4T to @john_example_bot        │
  │ The code works once and expires in 5 minutes.              │
  ╰────────────────────────────────────────────────────────────╯
  ✓ Pairing        Paired with •••••4821. Only this account can control John AI.
  ✓ Connection     Telegram connected
  ✓ Test message   Sent to your Telegram chat

✓ You are set up.

  ✓ Settings   personal mode, owner_demo
  ✓ Checks     Python, time zones, SQLite, secrets, storage
  ✓ Your data  pa.db for owner_demo
  ✓ Telegram   @john_example_bot paired with •••••4821
  ✓ Model      pa-qwen3.5-4b:8k is ready
  ○ Google     not connected (optional): john onboard google

Next
  1  Start John AI:   john run
  2  Then send /status to @john_example_bot in Telegram.
```


**Waiting for pairing.** The line below the card is redrawn in place on a terminal, about four times a second at most (spinner in `accent`, the time in bold):

```text
  ⠹ Waiting for you in Telegram  4:52 left  Ctrl-C to stop
```


and printed at most once a minute (first call and every full minute) in a pipe or log, with no animation:

```text
  Waiting for you in Telegram: 5:00 left
  Waiting for you in Telegram: 4:00 left
  Waiting for you in Telegram: 3:00 left
```


**Pairing outcomes** (`PairOutcome` hints, rewritten; shown as a muted indented line under the wait
line, never as a new error block):

| Outcome | Line |
|---|---|
| wrong code | `That code does not match. Copy it exactly as shown, capitals and digits.` |
| not private | `That came from a group. Pairing works only in a private chat with @john_example_bot. The code is used up; a new one is made next time.` |
| from a bot | `That message came from a bot, not from you, so it was refused.` |
| forwarded | `A forwarded message cannot pair. Send the code as a new message.` |
| edited | `An edited message cannot pair. Send the code as a new message.` |
| start without code | `You opened the bot without the code. Use the link above, or send /pair and the code.` |
| expired | `The code expired after 5 minutes and nothing was paired.` then the stop line `→ Check that you opened @john_example_bot (not another bot) in a private chat. Run john onboard telegram for a new code.` |
| locked | `The attempts are used up. Run john onboard telegram for a new code.` |

**A token that Telegram rejects** (401). The prompt repeats; the failure row has a fix line; the try
counter is on the fix line. After the third try the section stops with the one next action:

Colour (80 columns; tags name the style role):

```text
[bold]4/4 Telegram[/]
  Create a bot in Telegram: message [id]@BotFather[/], send [cmd]/newbot[/] and follow the
  steps. Then paste the token it gives you. Typing is hidden and the token is
  stored only in the Windows Credential Manager.
  Bot token [muted](hidden)[/]:
  [error]✗[/] Bot token      Telegram rejected that token. It was revoked or mistyped.
      [muted]→[/] Copy it again from [id]@BotFather[/] ([cmd]/mybots[/], API Token). [muted]Try 2 of 3.[/]
  Bot token [muted](hidden)[/]:
  [ok]✓[/] Bot token      Saved for [id]@john_example_bot[/]
```

Plain (`NO_COLOR` or no styles, 80 columns):

```text
4/4 Telegram
  Create a bot in Telegram: message @BotFather, send /newbot and follow the
  steps. Then paste the token it gives you. Typing is hidden and the token is
  stored only in the Windows Credential Manager.
  Bot token (hidden):
  ✗ Bot token      Telegram rejected that token. It was revoked or mistyped.
      → Copy it again from @BotFather (/mybots, API Token). Try 2 of 3.
  Bot token (hidden):
  ✓ Bot token      Saved for @john_example_bot
```


Colour (80 columns; tags name the style role):

```text
[bold]4/4 Telegram[/]
  [muted]Tries 1 and 2 were rejected the same way.[/]
  Bot token [muted](hidden)[/]:
  [error]✗[/] Bot token      Telegram rejected that token. It was revoked or mistyped.
      [muted]→[/] Copy it again from [id]@BotFather[/] ([cmd]/mybots[/], API Token). [muted]Try 3 of 3.[/]

[error]✗[/] [bold]Stopped at Telegram.[/] Three tokens in a row were rejected.
  [muted]Settings, Checks and Your data are done and kept.[/]
  [muted]→[/] Get a fresh token from [id]@BotFather[/], then run: [cmd]john onboard telegram[/]
```

Plain (`NO_COLOR` or no styles, 80 columns):

```text
4/4 Telegram
  Tries 1 and 2 were rejected the same way.
  Bot token (hidden):
  ✗ Bot token      Telegram rejected that token. It was revoked or mistyped.
      → Copy it again from @BotFather (/mybots, API Token). Try 3 of 3.

✗ Stopped at Telegram. Three tokens in a row were rejected.
  Settings, Checks and Your data are done and kept.
  → Get a fresh token from @BotFather, then run: john onboard telegram
```


**Resumed run.** Everything done is one muted line; the section that is not done shows its heading.
A new pairing code is made on each run (the old one is discarded), and the screen says so:

Colour (80 columns; tags name the style role):

```text
[accent]John AI setup[/] [muted]· personal mode · owner_demo[/]
Picking up where you left off: 3 of 4 steps are done.

[ok]✓[/] [bold]1/4 Settings[/]   [muted]already done[/]  personal mode, owner_demo
[ok]✓[/] [bold]2/4 Checks[/]     [muted]already done[/]
[ok]✓[/] [bold]3/4 Your data[/]  [muted]already done[/]  pa.db for owner_demo
[bold]4/4 Telegram[/]
  [ok]✓[/] Bot token      [muted]already saved[/]  [id]@john_example_bot[/] answers
  [ok]✓[/] Webhook        None set
  Open this link on the device where you use Telegram, then press Start:
  [muted]╭─ [/][bold]Pair your Telegram account[/][muted] ───────────────────────────────╮[/]
  [muted]│[/] [link]https://t.me/john_example_bot?start=Q9W4N2ZT6B[/]             [muted]│[/]
  [muted]│[/] No link? Send [cmd]/pair Q9W4N2ZT6B[/] to [id]@john_example_bot[/]        [muted]│[/]
  [muted]│[/] [muted]The code works once and expires in 5 minutes.[/]              [muted]│[/]
  [muted]╰────────────────────────────────────────────────────────────╯[/]
  [muted]A new code was made: the earlier one is no longer valid.[/]
```

Plain (`NO_COLOR` or no styles, 80 columns):

```text
John AI setup · personal mode · owner_demo
Picking up where you left off: 3 of 4 steps are done.

✓ 1/4 Settings   already done  personal mode, owner_demo
✓ 2/4 Checks     already done
✓ 3/4 Your data  already done  pa.db for owner_demo
4/4 Telegram
  ✓ Bot token      already saved  @john_example_bot answers
  ✓ Webhook        None set
  Open this link on the device where you use Telegram, then press Start:
  ╭─ Pair your Telegram account ───────────────────────────────╮
  │ https://t.me/john_example_bot?start=Q9W4N2ZT6B             │
  │ No link? Send /pair Q9W4N2ZT6B to @john_example_bot        │
  │ The code works once and expires in 5 minutes.              │
  ╰────────────────────────────────────────────────────────────╯
  A new code was made: the earlier one is no longer valid.
```


**The summary** (the `next` section) always ends the run, also when run alone. If a required
section is not done, it is not printed; the failure line and `Next:` are. Optional rows that are not
done show `○` in `muted`. If the model is not ready the Model row reads
`○ Model  Ollama is not reachable: start the Ollama app, then john onboard model` and one more line says
`Telegram works without it, but John AI cannot read your sources until the model answers.`

**ASCII rendering** of the Telegram section, as a pipe, `TERM=dumb` or a legacy console shows it
(Unicode glyphs mapped one for one; the panel uses `rich.box.ASCII`; the spinner line is absent):

Plain, ASCII profile (80 columns):

```text
4/4 Telegram
  Create a bot in Telegram: message @BotFather, send /newbot and follow the
  steps. Then paste the token it gives you. Typing is hidden and the token is
  stored only in the Windows Credential Manager.
  Bot token (hidden):
  + Bot token      Saved for @john_example_bot
  + Webhook        None set
  Open this link on the device where you use Telegram, then press Start:
  +- Pair your Telegram account -------------------------------+
  | https://t.me/john_example_bot?start=K7Q2M9XD4T             |
  | No link? Send /pair K7Q2M9XD4T to @john_example_bot        |
  | The code works once and expires in 5 minutes.              |
  +------------------------------------------------------------+
  + Pairing        Paired with *****4821. Only this account can control John AI.
  + Connection     Telegram connected
  + Test message   Sent to your Telegram chat
```


### 4c. `john onboard --non-interactive`

Never prompts, never calls Telegram. One row per section from `onboarding_status()`, the one next
action under each missing section, and a final line with the first required action. Exit code 1 when
a required section is missing, 0 when everything is done (the last line is then
`✓ Everything is set up. Start John AI: john run`).

Colour (80 columns; tags name the style role):

```text
[accent]John AI setup[/] [muted]· what is left[/]

  [ok]✓[/] Settings   personal mode, owner_demo
  [ok]✓[/] Checks     environment and storage are fine
  [warn]○[/] Your data  no database for owner_demo yet
      [muted]→[/] [cmd]john onboard instance[/]
  [warn]○[/] Telegram   no bot token saved
      [muted]→[/] [cmd]john onboard telegram[/]  [muted](needs you at the keyboard)[/]
  [muted]○[/] Model      [muted]optional:[/] Ollama is not reachable at http://127.0.0.1:11434
      [muted]→[/] Start the Ollama app, then run [cmd]john onboard model[/]

[warn]![/] 2 required steps are left. Next: [cmd]john onboard instance[/]
```

Plain (`NO_COLOR` or no styles, 80 columns):

```text
John AI setup · what is left

  ✓ Settings   personal mode, owner_demo
  ✓ Checks     environment and storage are fine
  ○ Your data  no database for owner_demo yet
      → john onboard instance
  ○ Telegram   no bot token saved
      → john onboard telegram  (needs you at the keyboard)
  ○ Model      optional: Ollama is not reachable at http://127.0.0.1:11434
      → Start the Ollama app, then run john onboard model

! 2 required steps are left. Next: john onboard instance
```


A section that needs the owner at the keyboard (`telegram`) says so on its fix line. Optional sections
(`model`, `google`) use a muted `○` and the word `optional:`.

### 4d. `john status`

Layout: title line, verdict, then fixed blocks in the order Runtime, Model, Sources, Telegram, Tasks.
Blocks never reorder (muscle memory); problems are found by the markers and by the verdict. A row is
`marker label detail`, and a problem row is followed by one fix line. Nothing in it is content: counts, names, states, times.

**Verdict logic.** A *problem* is a system-health row with a fix line or a required `○`; a *decision* is
a row that waits for you (suggestions, approvals). `0 problems, 0 decisions`: `✓ All good. Nothing needs you.`
`0 problems`: `✓ Healthy. 1 thing is waiting for you.` Otherwise `! 3 things need attention. Start with: john run`
(first fix command in block order). Self-healing rows (`Nothing to do`) do not count.

**Row catalogue** (one source of truth for the implementer; fix text is final copy):

| Block | Row, condition | Text | Fix line |
|---|---|---|---|
| Runtime | running, status file fresh | `✓ John AI  running, last tick 12 s ago` | |
| | running but no tick for 3+ min | `! John AI  running, but quiet for 3 min` | `john logs` |
| | not running, run recorded | `○ John AI  not running, last seen 09:12 today` (older than a day: `last seen Mon 26 Oct`) | `john run` |
| | never run | `○ John AI  never started` | `john run` |
| Model | Ollama unreachable | `✗ Ollama  not reachable at http://127.0.0.1:11434` | `Start the Ollama app, then run john status` |
| | model not installed | `✗ pa-qwen3.5-4b:8k  not installed` | `ollama pull qwen3.5:4b` and `ollama create pa-qwen3.5-4b:8k -f models/Modelfile` |
| | installed, not loaded | `✓ pa-qwen3.5-4b:8k  installed, loads when needed` | |
| | loaded | `✓ pa-qwen3.5-4b:8k  loaded, context 8192` | |
| | loaded with another context | `! pa-qwen3.5-4b:8k  context is 4096, John AI needs 8192` | the `ollama create` line |
| | hybrid search, index ready / lexical profile | `✓ Search  exact words and meaning` / `✓ Search  exact words` | |
| | `index_missing_personal` | `! Search  exact words only (meaning search needs a model)` | `ollama pull nomic-embed-text` |
| Sources | read recently | `✓ Gmail  last read 6 min ago` | |
| | no read yet | `– Gmail  waiting for the first read` | |
| | paused | `– Gmail  paused` | Open `john` and send `/resume gmail` |
| | disconnected | `✗ Gmail  disconnected` | `john onboard google` |
| | sync failing, `rate_limited` / `source_unavailable` | `! Gmail  Google is limiting requests (3 tries in a row)` / `John AI cannot reach Google (3 tries in a row)` | `Nothing to do: John AI retries on its own.` |
| | sync failing, `permission_denied` | `✗ Gmail  Google no longer accepts the saved sign-in` | `john onboard google` |
| | unreadable items | `! Gmail  2 unreadable items, the oldest from 3 d ago` | `john logs` |
| Telegram | not set up | `○ Telegram  not set up` | `john onboard telegram` |
| | ok | `✓ @john_example_bot  paired with •••••4821, last poll 3 s ago` | |
| | poll conflict (`owner_channel` failing, 409) | `✗ @john_example_bot  another program is polling this bot` | `Stop the other program (another John AI window, a script or a second computer).` |
| | token rejected | `✗ @john_example_bot  Telegram no longer accepts the saved token` | `john onboard telegram` |
| Tasks | counts | `✓ Open  2` | |
| | suggestions waiting | `! Suggestions  1 waiting for your decision` | `john tasks` |
| | approvals waiting | `! Approvals  1 waiting for you` (+ muted `2 expired without an answer`) | `john inbox` |
| | outcome unknown | `! Approvals  1 sent but never confirmed (John AI will not retry)` | `Check the result yourself, then run john why <task>` |

When John AI is not running, rows that only make sense while running are not flagged separately
(for example the Telegram poll age): one root cause, one fix.

**Healthy:**

Colour (80 columns; tags name the style role):

```text
[accent]John AI[/] [muted]· personal mode · owner_demo[/]

[ok]✓[/] [bold]Healthy.[/] 1 thing is waiting for you.

[accent]Runtime[/]
  [ok]✓[/] John AI               running, last tick 12 s ago
[accent]Model[/]
  [ok]✓[/] pa-qwen3.5-4b:8k   loaded, context 8192
  [ok]✓[/] Search             exact words and meaning
[accent]Sources[/]
  [ok]✓[/] Gmail              last read 6 min ago
  [ok]✓[/] Google Calendar    last read 6 min ago
[accent]Telegram[/]
  [ok]✓[/] [id]@john_example_bot[/]  paired with [id]•••••4821[/], last poll 3 s ago
[accent]Tasks[/]
  [ok]✓[/] Open               2
  [warn]![/] Suggestions        1 waiting for your decision
      [muted]→[/] [cmd]john tasks[/]
  [ok]✓[/] Approvals          none waiting
```

Plain (`NO_COLOR` or no styles, 80 columns):

```text
John AI · personal mode · owner_demo

✓ Healthy. 1 thing is waiting for you.

Runtime
  ✓ John AI               running, last tick 12 s ago
Model
  ✓ pa-qwen3.5-4b:8k   loaded, context 8192
  ✓ Search             exact words and meaning
Sources
  ✓ Gmail              last read 6 min ago
  ✓ Google Calendar    last read 6 min ago
Telegram
  ✓ @john_example_bot  paired with •••••4821, last poll 3 s ago
Tasks
  ✓ Open               2
  ! Suggestions        1 waiting for your decision
      → john tasks
  ✓ Approvals          none waiting
```


**With problems** (John AI stopped, search degraded, Gmail rate limited, one action unconfirmed):

Colour (80 columns; tags name the style role):

```text
[accent]John AI[/] [muted]· personal mode · owner_demo[/]

[warn]![/] [bold]3 things need attention.[/] Start with: [cmd]john run[/]

[accent]Runtime[/]
  [warn]○[/] John AI               not running, last seen 09:12 today
      [muted]→[/] [cmd]john run[/]  [muted](keep that window open)[/]
[accent]Model[/]
  [ok]✓[/] pa-qwen3.5-4b:8k   installed, loads when needed
  [warn]![/] Search             exact words only (meaning search needs a model)
      [muted]→[/] [cmd]ollama pull nomic-embed-text[/]
[accent]Sources[/]
  [warn]![/] Gmail              Google is limiting requests (3 tries in a row)
      [muted]→[/] [muted]Nothing to do: John AI retries on its own.[/]
  [ok]✓[/] Google Calendar    last read 6 min ago
[accent]Telegram[/]
  [ok]✓[/] [id]@john_example_bot[/]  paired with [id]•••••4821[/], last poll 14 min ago
[accent]Tasks[/]
  [ok]✓[/] Open               2
  [ok]✓[/] Suggestions        none waiting
  [warn]![/] Approvals          1 sent but never confirmed (John AI will not retry)
      [muted]→[/] Check the result yourself, then run [cmd]john why obl_3f2a9c[/]
```

Plain (`NO_COLOR` or no styles, 80 columns):

```text
John AI · personal mode · owner_demo

! 3 things need attention. Start with: john run

Runtime
  ○ John AI               not running, last seen 09:12 today
      → john run  (keep that window open)
Model
  ✓ pa-qwen3.5-4b:8k   installed, loads when needed
  ! Search             exact words only (meaning search needs a model)
      → ollama pull nomic-embed-text
Sources
  ! Gmail              Google is limiting requests (3 tries in a row)
      → Nothing to do: John AI retries on its own.
  ✓ Google Calendar    last read 6 min ago
Telegram
  ✓ @john_example_bot  paired with •••••4821, last poll 14 min ago
Tasks
  ✓ Open               2
  ✓ Suggestions        none waiting
  ! Approvals          1 sent but never confirmed (John AI will not retry)
      → Check the result yourself, then run john why obl_3f2a9c
```


**ASCII (pipe) rendering of the healthy screen**, the form a log or a test sees:

Plain, ASCII profile (80 columns):

```text
John AI | personal mode | owner_demo

+ Healthy. 1 thing is waiting for you.

Runtime
  + John AI               running, last tick 12 s ago
Model
  + pa-qwen3.5-4b:8k   loaded, context 8192
  + Search             exact words and meaning
Sources
  + Gmail              last read 6 min ago
  + Google Calendar    last read 6 min ago
Telegram
  + @john_example_bot  paired with *****4821, last poll 3 s ago
Tasks
  + Open               2
  ! Suggestions        1 waiting for your decision
      -> john tasks
  + Approvals          none waiting
```


`--verbose` adds, in muted text after each row, the connection ID, generation, queued and running job
counts, the raw run-status lines and the full database path. `--json` prints one object, schema-versioned:

```json
{"schema": 1, "mode": "personal", "owner": "owner_demo", "verdict": "attention", "attention": 3,
 "runtime": {"state": "stopped", "last_tick": "2026-10-28T08:12:00Z"},
 "problems": [{"area": "runtime", "code": "not_running", "fix": "john run"}],
 "decisions": [], "tasks": {"open": 2, "suggested": 0, "approvals": 0, "unconfirmed": 1}}
```

`john status --check` exits 1 when `attention > 0` (for scripts); plain `john status` exits 0 whenever it could render.

### 4e. `john doctor`

The existing checks, grouped, with the fix under each failure. Checks that cannot run because an
earlier one failed are `–` with `not checked: <reason>`. `--load` adds a fourth group, *Model in memory*
(loaded model, loaded context, GPU placement, other models). The final line counts problems; warnings are
listed but do not fail the exit code. Exit 1 when any check failed.

Display names: `python` Python, `time zone` Time zones, `sqlite` SQLite, `data dir` Data folder,
`secret store` Secret store, `storage` Disk encryption, `ollama host` Ollama address,
`ollama server` Ollama, `agent model` Model, `model num_ctx` Context size, `model capabilities`
Tool calling, `loaded model` Model loads, `loaded context` Context in memory, `gpu placement` GPU,
`resident models` Other models. Fix texts are the D3.18 `_FIXES` table, reworded to the voice above.
All good ends with `✓ Everything checks out.` and, without `--load`, the muted
`The model was not loaded. john doctor --load tests it (about 20 s).`

Colour (80 columns; tags name the style role):

```text
[accent]John AI health check[/] [muted]· personal mode[/]

[accent]This computer[/]
  [ok]✓[/] Python           3.12.13
  [ok]✓[/] Time zones       Europe/Brussels, 25 Oct clock change handled
  [ok]✓[/] SQLite           3.53.1 (search, WAL, foreign keys)
[accent]Storage and secrets[/]
  [ok]✓[/] Data folder      C:\Users\demo\AppData\Local\personal-assistant-agent
  [ok]✓[/] Secret store     Windows Credential Manager works
  [error]✗[/] Disk encryption  Not verified for the data folder
      [muted]→[/] Turn on BitLocker or Windows device encryption, or set PA_DATA_DIR
        to a folder on an encrypted drive. Then run [cmd]john doctor[/].
[accent]Local model[/]
  [ok]✓[/] Ollama           0.40.6 at http://127.0.0.1:11434 (this computer only)
  [error]✗[/] Model            pa-qwen3.5-4b:8k is not installed
      [muted]→[/] [cmd]ollama pull qwen3.5:4b[/]
      [muted]→[/] [cmd]ollama create pa-qwen3.5-4b:8k -f models/Modelfile[/]
  [muted]–[/] Context size     [muted]not checked: the model is missing[/]
  [muted]–[/] Tool calling     [muted]not checked: the model is missing[/]

[error]✗[/] [bold]2 problems.[/] Fix the first one, then run [cmd]john doctor[/] again.
```

Plain (`NO_COLOR` or no styles, 80 columns):

```text
John AI health check · personal mode

This computer
  ✓ Python           3.12.13
  ✓ Time zones       Europe/Brussels, 25 Oct clock change handled
  ✓ SQLite           3.53.1 (search, WAL, foreign keys)
Storage and secrets
  ✓ Data folder      C:\Users\demo\AppData\Local\personal-assistant-agent
  ✓ Secret store     Windows Credential Manager works
  ✗ Disk encryption  Not verified for the data folder
      → Turn on BitLocker or Windows device encryption, or set PA_DATA_DIR
        to a folder on an encrypted drive. Then run john doctor.
Local model
  ✓ Ollama           0.40.6 at http://127.0.0.1:11434 (this computer only)
  ✗ Model            pa-qwen3.5-4b:8k is not installed
      → ollama pull qwen3.5:4b
      → ollama create pa-qwen3.5-4b:8k -f models/Modelfile
  – Context size     not checked: the model is missing
  – Tool calling     not checked: the model is missing

✗ 2 problems. Fix the first one, then run john doctor again.
```


### 4f. `john logs`

Content-free activity from three places: the run-status history, job states and action states. Columns:
time, area (`run`, `sync`, `job`, `task`, `action`), a marker and a fixed phrase, and a short ID. Phrases
come from a closed table keyed by state; no free text from any source ever enters this screen. Counts
are allowed (`3 new items`). Newest last, last 20 entries by default (`--lines N`, at most 200).
`--follow` keeps printing new entries; its footer is `Following new activity. Ctrl-C stops.` and
Ctrl-C ends it silently with exit 0. Empty: `– No activity yet. Start John AI: john run`.
Non-TTY: the same lines with ASCII markers.

Colour (80 columns; tags name the style role):

```text
[accent]Recent activity[/] [muted]· newest last · times Europe/Brussels[/]

  [muted]Time[/]      [muted]Area[/]    [muted]What[/]                          [muted]Ref[/]
  14:12:40  run     [ok]✓[/] started
  14:13:02  sync    [ok]✓[/] Gmail: 3 new items
  14:13:04  job     [ok]✓[/] triage finished             [id]job_8c1f2a[/]
  14:13:05  task    [warn]![/] suggestion created          [id]obl_a41b77[/]
  14:18:30  sync    [ok]✓[/] Google Calendar: no changes
  14:24:11  action  [warn]![/] waiting for approval        [id]act_5d19e0[/]
  14:26:40  action  [ok]✓[/] approved, ready to send     [id]act_5d19e0[/]
  14:26:42  action  [ok]✓[/] sent and confirmed          [id]act_5d19e0[/]
  14:31:50  run     [warn]![/] Gmail is rate limited, retrying

Showing the last 9 entries. Keep watching: [cmd]john logs --follow[/]
```

Plain (`NO_COLOR` or no styles, 80 columns):

```text
Recent activity · newest last · times Europe/Brussels

  Time      Area    What                          Ref
  14:12:40  run     ✓ started
  14:13:02  sync    ✓ Gmail: 3 new items
  14:13:04  job     ✓ triage finished             job_8c1f2a
  14:13:05  task    ! suggestion created          obl_a41b77
  14:18:30  sync    ✓ Google Calendar: no changes
  14:24:11  action  ! waiting for approval        act_5d19e0
  14:26:40  action  ✓ approved, ready to send     act_5d19e0
  14:26:42  action  ✓ sent and confirmed          act_5d19e0
  14:31:50  run     ! Gmail is rate limited, retrying

Showing the last 9 entries. Keep watching: john logs --follow
```


### 4g. `john pairing list` and `john pairing approve <code>`

`list` shows pending requests from private chats only, newest first, at most 3, with the masked
Telegram ID, when it was asked and when it expires (1 hour). `approve` always asks for confirmation
with **No** as the default and names what will happen; `--yes` skips only the question.

What the list can show follows the pairing rules of the slice: only private chats are recorded (in a
group the bot answers `Pairing works only in a private chat with me.` and nothing appears here); a request
expires after 1 hour and then disappears; at most 3 are kept, the oldest is dropped when a fourth arrives.
Approving a code that expired or was dropped gives the same answer as an unknown code. If an owner is
already paired, `approve` refuses without `--replace`, and with it still asks the `[y/N]` question.

Colour (80 columns; tags name the style role):

```text
[accent]Pairing requests[/] [muted]· private chats with @john_example_bot[/]

  [muted]Code[/]    [muted]Telegram[/]   [muted]Asked[/]       [muted]Expires[/]
  [id]K7Q2M9[/]  [id]•••••4821[/]  4 min ago   in 56 min
  [id]Ab3dE9[/]  [id]•••••1157[/]  12 min ago  in 48 min

Approve one only if it is your own account: [cmd]john pairing approve K7Q2M9[/]
[muted]Other requests expire on their own after 1 hour.[/]

[accent]$[/] [typed]john pairing approve K7Q2M9[/]
Bind [id]•••••4821[/] as the owner of [id]@john_example_bot[/]?
Only say yes if that is your own Telegram account. [muted][y/N][/]: [typed]y[/]
[ok]✓[/] Paired. [id]•••••4821[/] can now control John AI from Telegram.
  [muted]→[/] Send [cmd]/status[/] to [id]@john_example_bot[/] to try it.
```

Plain (`NO_COLOR` or no styles, 80 columns):

```text
Pairing requests · private chats with @john_example_bot

  Code    Telegram   Asked       Expires
  K7Q2M9  •••••4821  4 min ago   in 56 min
  Ab3dE9  •••••1157  12 min ago  in 48 min

Approve one only if it is your own account: john pairing approve K7Q2M9
Other requests expire on their own after 1 hour.

$ john pairing approve K7Q2M9
Bind •••••4821 as the owner of @john_example_bot?
Only say yes if that is your own Telegram account. [y/N]: y
✓ Paired. •••••4821 can now control John AI from Telegram.
  → Send /status to @john_example_bot to try it.
```


Error cases. Each ends in the exact next command:

Colour (80 columns; tags name the style role):

```text
[accent]$[/] [typed]john pairing list[/]
[muted]–[/] No pairing requests.
  [muted]→[/] In a private chat with [id]@john_example_bot[/], send [cmd]/start[/] from your own
    account, then run this again.

[accent]$[/] [typed]john pairing approve ZZ9999[/]
[error]✗[/] No pairing request with code [id]ZZ9999[/]. It may have expired (they last 1 hour).
  [muted]→[/] [cmd]john pairing list[/] shows the open requests.

[accent]$[/] [typed]john pairing approve K7Q2M9[/]
[error]✗[/] John AI is already paired with [id]•••••9034[/].
  [muted]Approving another account would change who controls John AI.[/]
  [muted]→[/] To replace it: [cmd]john pairing approve K7Q2M9 --replace[/]
```

Plain (`NO_COLOR` or no styles, 80 columns):

```text
$ john pairing list
– No pairing requests.
  → In a private chat with @john_example_bot, send /start from your own
    account, then run this again.

$ john pairing approve ZZ9999
✗ No pairing request with code ZZ9999. It may have expired (they last 1 hour).
  → john pairing list shows the open requests.

$ john pairing approve K7Q2M9
✗ John AI is already paired with •••••9034.
  Approving another account would change who controls John AI.
  → To replace it: john pairing approve K7Q2M9 --replace
```


### 4h. First run: John AI is not set up

`john` with no arguments, in a fresh state, on a terminal: this card, then the question. `Enter` or `y`
runs `john onboard` in the same process; `n` ends with exit 0. Not on a terminal, or for any other verb
(`john run`, `john connect`, `john telegram pair`): the card without the question, exit 1 for those verbs
and 0 for the bare command (it only guides). `pa` behaves the same. The D3.18 one-liner
(`John AI isn't set up yet. Run: uv run pa onboard`) stays as the first line of the card so existing
tests keep matching; the card adds the explanation and uses the right program name.

Colour (80 columns; tags name the style role):

```text
[accent]John AI[/] isn't set up yet.

  John AI needs an owner name, a Telegram bot and a quick check of this
  computer. Setup takes about 3 minutes, and you can stop and continue.

  Run  [cmd]john onboard[/]

[accent]Set it up now?[/] [muted][Y/n][/]:
```

Plain (`NO_COLOR` or no styles, 80 columns):

```text
John AI isn't set up yet.

  John AI needs an owner name, a Telegram bot and a quick check of this
  computer. Setup takes about 3 minutes, and you can stop and continue.

  Run  john onboard

Set it up now? [Y/n]:
```


### 4i. Ctrl-C in the middle of onboarding

The live line is cleared, the terminal gets a clean new line, the exit code is 130, and there is no
traceback. The message names what is done and the one command that continues. `john onboard` after this
shows the resumed screen from 4b. The same wrap applies to every command: Ctrl-C ends it with `– Stopped.`
and a resume hint where a resume exists.

Colour (80 columns; tags name the style role):

```text
[bold]4/4 Telegram[/]
  [ok]✓[/] Bot token      Saved for [id]@john_example_bot[/]
  [ok]✓[/] Webhook        None set
  [accent]⠹[/] Waiting for you in Telegram  [bold]3:41[/] left  [muted]Ctrl-C to stop[/]
[muted]^C[/]
  [muted]–[/] Pairing        [muted]Not paired yet[/]

[muted]–[/] [bold]Stopped.[/] Nothing is half-done.
  [muted]Done so far: Settings, Checks, Your data, Bot token.[/]
  [muted]→[/] [cmd]john onboard[/] continues at Telegram pairing (with a new code).
```

Plain (`NO_COLOR` or no styles, 80 columns):

```text
4/4 Telegram
  ✓ Bot token      Saved for @john_example_bot
  ✓ Webhook        None set
  ⠹ Waiting for you in Telegram  3:41 left  Ctrl-C to stop
^C
  – Pairing        Not paired yet

– Stopped. Nothing is half-done.
  Done so far: Settings, Checks, Your data, Bot token.
  → john onboard continues at Telegram pairing (with a new code).
```


### 4j. The status screen at 60 columns

Compact layout: the verdict wraps, a detail that does not fit moves under its label at indent 6, the
label column is still at most 18, and fix lines keep their indent.

Colour (60 columns; tags name the style role):

```text
[accent]John AI[/] [muted]· personal mode · owner_demo[/]

[warn]![/] [bold]3 things need attention.[/]
  Start with: [cmd]john run[/]

[accent]Runtime[/]
  [warn]○[/] John AI               not running, last seen 09:12
      [muted]→[/] [cmd]john run[/]
[accent]Model[/]
  [ok]✓[/] pa-qwen3.5-4b:8k   installed, loads when needed
  [warn]![/] Search             exact words only (no meaning search)
      [muted]→[/] [cmd]ollama pull nomic-embed-text[/]
[accent]Sources[/]
  [warn]![/] Gmail              Google is limiting requests
      [muted]→[/] [muted]Nothing to do: John AI retries.[/]
  [ok]✓[/] Google Calendar    last read 6 min ago
[accent]Telegram[/]
  [ok]✓[/] [id]@john_example_bot[/]
      paired with [id]•••••4821[/], last poll 14 min ago
[accent]Tasks[/]
  [ok]✓[/] Open               2
  [ok]✓[/] Suggestions        none waiting
  [warn]![/] Approvals          1 sent, never confirmed
      [muted]→[/] Check it yourself: [cmd]john why obl_3f2a9c[/]
```

Plain (`NO_COLOR` or no styles, 60 columns):

```text
John AI · personal mode · owner_demo

! 3 things need attention.
  Start with: john run

Runtime
  ○ John AI               not running, last seen 09:12
      → john run
Model
  ✓ pa-qwen3.5-4b:8k   installed, loads when needed
  ! Search             exact words only (no meaning search)
      → ollama pull nomic-embed-text
Sources
  ! Gmail              Google is limiting requests
      → Nothing to do: John AI retries.
  ✓ Google Calendar    last read 6 min ago
Telegram
  ✓ @john_example_bot
      paired with •••••4821, last poll 14 min ago
Tasks
  ✓ Open               2
  ✓ Suggestions        none waiting
  ! Approvals          1 sent, never confirmed
      → Check it yourself: john why obl_3f2a9c
```


---

## 5. Interaction details

### 5.1 Prompts and defaults

All prompting goes through the `Console` protocol (`say`, `ask`, `ask_secret`, `confirm`, `step`,
`countdown`); `RichConsole` is the only implementation that draws.

| Kind | Looks like | Rules |
|---|---|---|
| Text with default | `  Owner name [owner_demo]: ` | Default in muted brackets; Enter accepts it; input is trimmed; an invalid answer prints one `rule` line in `warn` (`Use 3 to 40 characters: lower-case letters, digits and underscores, starting with a letter.`) and asks again; at most 3 tries, then the section stops with its next action. No default: no brackets. |
| Choice in the question | `  Use your real accounts (personal) or a safe demo (fixture)? [personal]: ` | The options are in the question text (pinned by tests); the answer must be one of them, case-insensitive. |
| Yes or no | `  Replace it with a new token? [Y/n] ` | Capital letter is the default; `y`, `yes`, `n`, `no` in any case; anything else prints `Please answer y or n.` and asks again. |
| Secret | `  Bot token (hidden): ` | See 5.3. |
| Press Enter | `  Start the Ollama app, then press Enter to retry (type skip to continue without it): ` | At most 20 retries; `skip` ends the section as `to do`. |
| Numbered pick | `  Which one? [1, Enter to cancel]: ` | Numbers 1 to 9 from a list just printed. |

Prompts are indented 2 under their heading. The answer is never re-printed on a terminal (the
terminal already shows it). **When stdin is not a terminal** the prompt is printed followed by the answer
that was read, on the same line (`Owner name [owner_demo]: owner_demo`), so a transcript of a scripted run
reads like a real one; a secret is shown as `(hidden)`.

### 5.2 Confirmations

- **Default No** for anything that changes who controls John AI or sends something: `pairing approve`,
  `/approve`, replacing the owner binding, replacing a stored token (that one defaults to Yes because the old
  one no longer works). **Default Yes** for steps that are the reason the command was run.
- A confirmation names the real thing: `Bind •••••4821 as the owner of @john_example_bot?`, not `Are you sure?`.
- Without a terminal and without `--yes`, a confirmation is not answered by guessing:
  `✗ This needs a yes or no from you.` then `→ Run it in a terminal, or add --yes.` Exit 1.

### 5.3 Secret input

`ask_secret` uses `getpass` (no echo; on Windows `msvcrt`, so there are no asterisks and none are
wanted). Paste works in Windows Terminal (Ctrl+V, right click). The value is stripped of whitespace and
validated by shape before any network call; errors never include the value, its length or any part of it.
If stdin is not a terminal, `ask_secret` refuses (`✗ The bot token can only be typed at a hidden prompt.`
then `→ Run john onboard telegram in a terminal.`) instead of letting `getpass` fall back to echoing.
After a good token the screen says `Saved for @john_example_bot`. Tokens, OAuth values and approval
codes never reach `say`, `step`, logs, exceptions or snapshots; a canary test enforces it.

### 5.4 Spinners and progress

- **Threshold**: an operation that has not finished after 300 ms shows a spinner line
  (`⠋ Checking the bot token with Telegram`). Faster operations show only their result. Implement with
  a timer that starts `Console.status` after 0.3 s and stops it on exit of a context manager.
- **Elapsed time**: after 10 s the spinner line appends muted `· 14 s`. Model loading takes 17 s or
  more, so `john doctor --load` shows `⠋ Loading the model onto the GPU · 14 s`.
- **End**: the spinner line is replaced in place by the result line (`✓`/`✗`/`–` with the text), never
  left behind and never followed by a duplicate.
- **No percentage bars**: totals are unknown. Waiting for the owner is a countdown line (5.4a).
- **Pipe, `TERM=dumb`, legacy console**: no animation, no cursor movement. The result line is printed
  when the operation ends; an operation that waits for a person prints its label once.

| Operation | Spinner text | Result |
|---|---|---|
| Bot token check (`getMe`) | `Checking the bot token with Telegram` | `Saved for @john_example_bot` |
| Webhook check and clear | `Checking for a webhook` | `None set` / `Removed. ...` |
| Environment checks | `Checking this computer` | `... are fine` |
| Database creation | `Creating your database` | `Created the database for owner_demo` |
| Telegram connect | `Registering Telegram` | `Telegram connected` |
| Test message | `Sending a test message` | `Sent to your Telegram chat` |
| Ollama probe | `Asking Ollama` | `pa-qwen3.5-4b:8k is ready` |
| `doctor --load` | `Loading the model onto the GPU · 14 s` | `Model loads` |
| `status` data | `Reading status` (appears only if the model probe is slow) | the screen |
| Google consent | `Waiting for Google in your browser` (countdown to the timeout) | `Gmail and Google Calendar connected` |
| Pairing | `Waiting for you in Telegram  4:52 left  Ctrl-C to stop` | `Paired with •••••4821 ...` |

**5.4a Countdown.** `countdown(label, remaining_s)` is called repeatedly with a falling value. On a
terminal one line is redrawn at most four times a second: `⠹ Waiting for you in Telegram  4:52 left  Ctrl-C
to stop` (time in bold). It is erased when the next `step()` or `say()` arrives. In a pipe it prints on the
first call and then each time the remaining minutes change.

### 5.5 Completion and history (standard library only)

| | Linux, macOS | Windows |
|---|---|---|
| `readline` | `import readline` succeeds | CPython has none; do not add `pyreadline3` (no new dependency) |
| Tab completion | Commands after `/`; short IDs after `/why /accept /dismiss /approve /deny /reissue`; source names after `/pause /resume`. `readline.set_completer_delims(" ")`; on libedit (`"libedit" in readline.__doc__`) bind with `rl_complete`. Candidates come from one read of the database, cached for 2 s. | None. Replacements: unique-prefix run of read-only commands, the numbered pick, short IDs, `did you mean`. |
| Line editing, Up/Down | `readline` | The console host (Windows Terminal, conhost) provides them for `input()`; F7 shows history. |
| History across sessions | `readline.read_history_file` / `write_history_file` on `<data dir>\cli_history`, 200 lines, written with owner-only permissions | Not available |
| What is never saved | Lines starting with `/approve`, `/correct`, `/reissue`, any line that is not a slash command, and any line containing a pairing code | |

The completer never calls the network or Ollama. If `readline` import fails or the history file is
unreadable, the session works without it and says nothing.

### 5.6 Exit codes

| Code | Meaning |
|---|---|
| 0 | Done, or nothing to do; `john status` rendered; `john` session left with `/quit` or Ctrl-D; bare `john` when not set up (it only guides) |
| 1 | Something is wrong or missing and the screen said what: doctor failure, onboarding stopped, required section missing with `--non-interactive`, pairing refused, a command refused, `status --check` with problems, first-run card for any verb that needs setup |
| 2 | Wrong usage (unknown option, missing argument): argparse's own message, then `Try john --help.` |
| 130 | Interrupted with Ctrl-C during `onboard`, `run`, `sync` or another long command |

### 5.7 Flags

| Flag | Applies to | Effect |
|---|---|---|
| `-v`, `--verbose` | everything | Appends internal names, full IDs, error categories and paths in muted text. Never secrets or content. |
| `--json` | `status`, `doctor`, `onboard --non-interactive`, `pairing list`, `logs` (not `--follow`) | One JSON document (or one object per line for `logs`), `"schema": 1`, no styles, no spinner, the same exit code as the text form. Recommended because the views are dataclasses already. |
| `--no-color` | everything | Same as `NO_COLOR=1` |
| `--ascii` | everything | ASCII glyph set |
| `--yes` | `pairing approve` | Skip the confirmation question only |
| `--flow quickstart\|advanced` | `onboard` | Section set |
| `--non-interactive` | `onboard` | Print what is missing; never prompt |
| `--load` | `doctor` | Load the model and check residency |
| `--lines N`, `--follow` | `logs` | Entries to show, keep watching |
| `--all` | `tasks` | Every task instead of the first 10 |
| `--version` | root | `John AI 0.1.0 (Python 3.12.13)` |

### 5.8 Keyboard interrupt

- **Top level.** `main()` catches `KeyboardInterrupt` and `EOFError` once; no command lets a traceback
  out. `BrokenPipeError` (for example `john logs | head`) exits 0 quietly after redirecting stdout to the null device.
- **At the session prompt.** The first Ctrl-C clears the input line and prints the muted hint
  `Press Ctrl-C again or type /quit to leave.` once; a second Ctrl-C at an empty prompt, or Ctrl-D (Windows:
  Ctrl-Z then Enter) leaves with exit 0. Ctrl-C while a command runs cancels that command and returns to the prompt.
- **In `onboard`.** The live line is cleared, a new line is started, the stop message (4i) is printed and the
  exit code is 130. Nothing is half-written because every step is idempotent and written last.
- **`run`.** The supervisor drains for up to 10 s. The CLI prints `– Stopping. Finishing the current work (up to 10 s).` and
  then `✓ John AI stopped.`
- **`logs --follow`.** Stops silently, exit 0.

---

## 6. Degradation matrix

### 6.1 How the profile is chosen

`detect_profile(stream, env, flags)` decides once per run. First match wins for each property:

| Property | Rule |
|---|---|
| `color` | `False` if `--no-color`, `NO_COLOR` set and non-empty, `TERM=dumb`, or the stream is not a TTY (unless `FORCE_COLOR` is set and non-empty); else `True` |
| `styles` (bold, dim, underline) | `False` if not a TTY or `TERM=dumb` or legacy console; else `True` (also under `NO_COLOR`) |
| `unicode` | `False` if `--ascii` or `JOHN_ASCII`; `True` if `JOHN_UNICODE`; `False` if not a TTY, `TERM=dumb`, legacy Windows console, a stream encoding that cannot encode the glyph set, or Windows without `WT_SESSION` / `TERM_PROGRAM` / `ConEmuANSI`; else `True` |
| `live` (spinner, in-place lines) | `True` only if a TTY, not `TERM=dumb`, not legacy Windows |
| `width` | `COLUMNS` env, else `shutil.get_terminal_size`, else 80; then `min(w, 80)`, minus 1 on the legacy Windows console, floor 40; `compact = width < 72` |
| `hyperlinks` | Off everywhere (no OSC 8): URLs are printed as text and never truncated |

### 6.2 What changes

| | TTY with colour (Windows Terminal, Linux terminal) | `NO_COLOR` on a TTY | Pipe or redirect | `TERM=dumb` | Legacy Windows console (conhost without VT, cp437/cp1252) |
|---|---|---|---|---|---|
| Colour | The palette | None | None (`FORCE_COLOR` turns it on) | None | 16-colour through Rich's Win32 path; `muted` has no style |
| Bold, dim, underline | Yes | Yes | No | No | Bold yes, dim no |
| Glyphs | Unicode | Unicode | ASCII | ASCII | ASCII |
| Panel box | Rounded | Rounded | `rich.box.ASCII` | ASCII | ASCII |
| Spinner, countdown | Animated, in place | Animated, in place | Result line only; countdown once a minute | Result line only | Result line only (no animation) |
| Prompts | Yes | Yes | Prompt and the answer read are printed; secrets refuse | Yes if stdin is a TTY (plain `input()`) | Yes |
| Width | Terminal, max 80 | same | `COLUMNS` or 80 | `COLUMNS` or 80 | Terminal minus 1, max 80 |
| Blank lines | Same | Same | Same | Same | Same |
| Masked values | `•••••4821` | `•••••4821` | `*****4821` | `*****4821` | `*****4821` |
| Session history, Tab | `readline` where available | same | no session | no | none |
| Typical test | `snap: color` | `snap: plain80` | `snap: ascii80` | `snap: ascii80` | `snap: ascii80` + encode check |

The ASCII profile must be encodable in cp1252 and cp437 (`text.encode("cp1252")` and `.isascii()` both pass);
Unicode output goes through a stream that can take it or the profile is ASCII, so `UnicodeEncodeError` cannot
happen. Alignment is computed after the glyph set is chosen, using Rich cell widths.

### 6.3 Snapshot tests that pin the plain renderings

A tiny helper `assert_snapshot(name, text)` in `tests/conftest.py` compares with
`tests/snapshots/cli/<name>.<profile>.txt` and rewrites the file when `UPDATE_SNAPSHOTS=1` (no new
dependency). Every snapshot test fixes: clock 2026-10-28 14:32:00 Europe/Brussels, width, profile, IDs,
`JOHN_CMD_PREFIX=""` (so hints say `john ...`), and synthetic data only. Profiles: `plain80` (Unicode, no style,
80), `ascii80` (pipe), `plain60` (compact), and `color80` (ANSI kept) for a few screens.

| # | Snapshot | Profiles |
|---|---|---|
| 1 | Session banner: running, not running, demo mode, with approval waiting | plain80, ascii80 |
| 2 | `/help` and `/help approve` | plain80 |
| 3 | `/tasks`: full, empty, only suggestions, minimal replies on, 11 tasks (`+1 more`) | plain80, plain60 |
| 4 | Unknown command with a suggestion; without; free text; ambiguous prefix | plain80 |
| 5 | `/why` with and without minimal replies; `/inbox`; `/approve` card; `/approve` with a lost code | plain80 |
| 6 | Mutating command replies: accept, dismiss, already decided, not found, stale revision, pause, resume | plain80 |
| 7 | `onboard` happy path (scripted answers, fake Bot API); quickstart and advanced | plain80, ascii80, color80 |
| 8 | `onboard` resumed (3 of 4 done); fully done; 401 once; 401 three times; wrong chat type; expired code; Ollama missing | plain80 |
| 9 | `onboard` Ctrl-C at the wait line and at the token prompt (exit 130) | plain80 |
| 10 | `onboard --non-interactive`: fresh, partly done, complete | plain80, plain60 |
| 11 | `status`: healthy, all problem rows of the catalogue (one snapshot each group), demo mode, nothing yet | plain80, ascii80, plain60 |
| 12 | `doctor`: all ok, failures with fixes, `--load` | plain80, ascii80 |
| 13 | `logs`: normal, empty, 25 entries, fixture bodies and titles absent | plain80 |
| 14 | `pairing list`: empty, 1, 3 pending; `approve` success; group chat; expired; unknown; fourth request; already paired | plain80 |
| 15 | First-run card: bare `john`, `john run`, non-TTY | plain80 |
| 16 | `--verbose` of status and of an error (internal names present only here) | plain80 |
| 17 | `--json` of status, doctor, pairing list (keys and types) | json |

Property and degradation tests (parametrised over every screen builder):

| Test | Asserts |
|---|---|
| `test_width_budget` | For widths 80, 60, 40 and worst-case data (80-character title, 60-character path, 40-character owner name): `len(line) <= width`, no line with trailing space, no tab |
| `test_profile_matrix` | The detection table in 6.1, parametrised over env, TTY flag, encoding and platform |
| `test_no_ansi_without_color` | `NO_COLOR`, pipe and `TERM=dumb` output contain no `\x1b[3` colour sequence; pipe and `TERM=dumb` contain no `\x1b` at all |
| `test_ascii_profile_encodable` | ASCII profile output is `.isascii()` and encodes in `cp1252` |
| `test_legacy_console` | A fake Windows console without VT: ASCII glyphs, no spinner frames, width minus 1 |
| `test_markup_injection` | A title `[red]x[/red]`, `[link=http://x]y[/link]`, `\x1b[31m`, a bidi override, `\r` and a 10,000-character title render literally or sanitised, never as styles, never raise |
| `test_secret_canary` | The token string, a message body, the unmasked Telegram ID and a nonce are fed to every screen and never appear in default or `--verbose` output |
| `test_glossary_words` | None of `obligation payload nonce generation revision quarantine lease fixture stale_revision` appears in a default-mode snapshot (the one pinned onboarding question is excluded) |
| `test_every_problem_has_a_fix` | In status, doctor, non-interactive and the banner: rows with `✗`, `!` or a required `○` equal fix lines plus inline arrows |
| `test_marker_has_text` | In every plain snapshot a marker is followed by a space and text |
| `test_no_style_literals` | No colour name, `\x1b`, `✓✗…` or box character literal in `src/pa/cli/` outside `theme.py` |
| `test_secret_never_echoed` | `ask_secret` never writes to the output stream; refuses on non-TTY stdin |
| `test_spinner_threshold` | An operation under 300 ms (fake clock) shows no spinner line; over shows exactly one and the result |
| `test_ctrl_c_everywhere` | `KeyboardInterrupt` raised at every onboarding step and in the session: exit 130 / prompt back, no traceback text |
| `test_pipe_closed` | `BrokenPipeError` on write exits 0 without a message |

---

## 7. Implementation note

### 7.1 Module layout

Only modules that exist because a screen needs them; each is small. Everything about how things look is in
`theme.py` and `render.py`; screens never name a colour or a glyph.

```
src/pa/cli/
  __init__.py
  theme.py        palette (Role -> Style), Glyphs (UNICODE, ASCII), Profile, detect_profile, build_console
  render.py       Ui: heading, row, fix, table, panel, para, verdict, error, spinner, live_line;
                  formatters: fmt_when, fmt_ago, fmt_in, fmt_clock, mask_id, short_id, shorten,
                  shorten_path, plural, safe_text, cmd
  voice.py        Copy that is not a screen: glossary maps (state -> word), ErrorCategory -> copy,
                  step titles and details, PairOutcome hints, rewrite of owner-command replies, did_you_mean
  views.py        Pure view models and builders (no printing): StatusView, DoctorView, TasksView,
                  LogsView, PairingView, BannerView; build_*_view() read services and return dataclasses
  screens.py      draw_*() functions: draw_banner, draw_help, draw_tasks, draw_why, draw_inbox,
                  draw_status, draw_doctor, draw_logs, draw_pairing_list, draw_not_set_up, draw_missing
  console.py      RichConsole: the onboarding Console protocol on top of Ui
  session.py      Session: loop, dispatcher, resolver (short IDs, source names), completer, history
  pairing.py      `john pairing list|approve` (calls the telegram.py pending-request functions)
  main.py         parser extras (global flags), run_john(argv, prog) -> int, exit-code and Ctrl-C handling
```

`pa.app.main` stays the single entry: it calls `run_john` for `john`-only verbs and delegates to the
existing handlers for every `pa` verb, wrapping their output through the same `Ui` when the verb has
a screen here. `pa` and `john` differ only in the banner program name.

### 7.2 The public surface the screens use

```python
# theme.py
class Role(StrEnum): ACCENT, OK, WARN, ERROR, MUTED, ID, CMD, LINK, BOLD
THEME: rich.theme.Theme                    # Role -> the style strings of section 2.1
@dataclass(frozen=True, slots=True)
class Glyphs: done; failed; attention; todo; skipped; fix; prompt; mask; sep; ellipsis; rule
              spinner: str; box: rich.box.Box
UNICODE: Glyphs; ASCII: Glyphs
@dataclass(frozen=True, slots=True)
class Profile: color: bool; styles: bool; unicode: bool; live: bool; legacy: bool
               width: int; compact: bool; glyphs: Glyphs
def detect_profile(stream: TextIO, env: Mapping[str, str], flags: Flags, *, platform: str = sys.platform) -> Profile
def build_console(profile: Profile, file: TextIO | None = None) -> rich.console.Console
    # markup=False, highlight=False, emoji=False, soft_wrap=False; width and legacy_windows set from profile

# render.py
class Marker(StrEnum): DONE, FAILED, ATTENTION, TODO_REQUIRED, TODO_OPTIONAL, SKIPPED
class Ui:
    def __init__(self, console: Console, profile: Profile, *, prog: str = "john", in_session: bool = False)
    def title(self, *facts: str) -> None                      # "John AI" + muted facts
    def verdict(self, marker: Marker, bold: str, rest: str = "") -> None
    def heading(self, text: str) -> None
    def block(self, heading: str, rows: Sequence[Row]) -> None  # aligns labels; draws fix lines
    def row(self, marker: Marker, label: str | Text, detail: str | Text = "", *, fix: Sequence[str] = (), label_width: int | None = None) -> None
    def fix(self, *commands_or_text: str | Text, indent: int = 6) -> None
    def table(self, columns: Sequence[Column], rows: Sequence[Sequence[str | Text]], *, stacked: Callable[[Sequence[Text]], Sequence[Text]] | None = None) -> None
    def panel(self, lines: Sequence[str | Text], *, title: str | None = None) -> None
    def para(self, text: str, *, indent: int = 0, muted: bool = False) -> None   # wraps words at width
    def error(self, what: str, why: str | None = None, do: str | None = None, *, category: str | None = None) -> None
    def blank(self) -> None                                   # at most one blank line in a row
    def spinner(self, label: str) -> ContextManager[Spinner]  # appears after 0.3 s; replaced by the result
    def live_line(self) -> LiveLine                           # countdown
    def say_cmd(self, *words: str) -> Text                    # "john onboard telegram" (+ "uv run " when needed)
# Row = dataclass(marker, label, detail, fix: tuple[str, ...]); Column = dataclass(header, width | None, align)
def fmt_when(value: datetime | date | None, now: datetime, *, uncertain: bool = False) -> str
def fmt_ago(value: datetime, now: datetime) -> str            # "6 min ago"
def fmt_in(value: datetime, now: datetime) -> str             # "in 9 min"
def fmt_clock(seconds: int) -> str                            # "4:52"
def mask_id(value: str | int, glyphs: Glyphs) -> str          # "•••••4821"
def short_id(full: str, taken: Collection[str] = ()) -> str   # "obl_3f2a9c" (grows on collision)
def shorten(text: str, width: int, glyphs: Glyphs) -> str     # end ellipsis, cell-width aware
def shorten_path(path: str, width: int, glyphs: Glyphs) -> str
def plural(n: int, one: str, many: str | None = None) -> str
def safe_text(text: str) -> str                               # reuse pa.channel.commands.clean_line
```

Building text safely: screens build `rich.text.Text` objects (`Text.assemble((value, Role.ID), " ", ...)`)
or pass plain `str` to `Ui` methods, which wrap them in `Text`. `Console.print(..., markup=False)` is the
only form used for data. Never concatenate untrusted strings into a markup string, and never call
`Console.print` with a bare `str` that came from a source, a model or the user without `safe_text`.

### 7.3 Screen and view contract

```python
# views.py / screens.py
build_status_view(settings, store, owner, now, *, run_view, onboarding: list[SectionStatus], ollama: OllamaProbe | None) -> StatusView
draw_status(ui: Ui, view: StatusView, *, verbose: bool = False) -> None
view_to_json(view: StatusView) -> dict[str, object]            # for --json, schema 1
```
The same pattern for doctor (`DoctorView` from the existing `Check` list plus fix texts), tasks, logs, pairing,
banner and the missing-sections screen (`list[SectionStatus]`). View builders only read: the database
(`read_status`, `ObligationService`, `pending_actions`, `read_inbox`), the run status file, the keyring
(for "is a token stored", never the value), the loopback Ollama (`/api/ps`, `/api/tags`, `/api/version`)
and `onboarding_status()`. They return counts, short IDs, states, times and fixed phrases; never a body or a token.

### 7.4 What the code must not do

- No colour name, ANSI escape, glyph or box character literal outside `theme.py`.
- No `print` in `pa/cli` except through `Ui` (the plain `PlainConsole` of `pa/ops` keeps its own `print`).
- No `rich.print`, `Console.print` of unsanitised data, `rich.markup` strings built from data, `rich.pretty` or
  Rich tracebacks (`rich.traceback.install` is not called).
- No new dependency; `readline` is imported inside `try/except ImportError`.
- No network call to draw a screen except the loopback Ollama probe for `status`/`doctor` with a 2 s timeout.

### 7.5 Suggested order of work

1. `theme.py`, `render.py` formatters and `Ui` with the snapshot helper and the width/profile tests (they
   do not need any service).
2. `console.py` (onboarding) and the happy-path snapshot; then `status`, `doctor`, `non-interactive`.
3. `session.py` with banner, `/help`, `/tasks`, `/why`, `/inbox`, `/approve`, unknown command.
4. `pairing.py`, `logs`, first-run card, `--json`, `--verbose`.
5. UX review against this file at 80 and 60 columns, colour and `NO_COLOR`.

---

## 8. Decisions and seam requests for the orchestrator

Where this spec goes beyond the slice text or needs a small change outside `src/pa/cli/`, it is listed here
so it can be approved or refused before coding. Each is backwards compatible.

| # | Item | Why | Needs |
|---|---|---|---|
| 1 | **Short IDs with unique-prefix resolution** (`obl_3f2a9c`). The full ID is 36 characters and does not fit a table at 80 columns. | Readability, typing | A resolver in `session.py` that lists IDs through existing services; no schema change |
| 2 | **`/inbox` and `/reissue` in the session**, and `john inbox\|tasks\|why\|approve\|deny\|reissue` without `--db/--owner` (defaults from `PA_DATA_DIR`, `PA_MODE`, `PA_RUN_OWNER`) | They exist as `pa` verbs with required flags; fix lines in `status` and `doctor` must be commands that work as typed | `channel/cli.py` makes `--db` and `--owner` required, and is not in the slice's allowed paths: either add it for that one change, or register the `john` verbs in `pa/cli/main.py` and call `OwnerCli` directly |
| 2b | **`status` has two forms**: with explicit `--db` and `--owner` it prints the legacy text, so existing tests pass unchanged; without them (both `john` and `pa`) it draws the dashboard of 4d | Acceptance 6 (existing verbs unchanged) and the new dashboard | None |
| 3 | **Masked ID shows the last 4 digits** (`•••••4821`) instead of the current `user ...821, chat ...821` (`TelegramBinding.masked()`) | The owner's example; one place for masking | `mask_id()` used by the CLI; `masked()` may stay for the plain console |
| 4 | **Console protocol seam** (D3.18 `Console`): (a) `say(text, *, kind="text")` with `kind` in `text`, `hint`, `link`, `command`, `warn`; (b) doctor lines emitted as `step("doctor: <name>", DONE/FAILED, detail)` instead of `say("[ok] ...")`; (c) `StepState.TODO` and `StepState.ALREADY` (replacing the `"already done: "` and `"to do: "` prefixes inside `SKIPPED`); (d) step names follow `<section>` / `<section>: <step>`. | The Rich console cannot restyle pre-formatted strings without parsing them | A small edit in D3.18's `onboard.py` and its fake console; until then the Rich console reads the prefixes and the name convention |
| 5 | **Onboarding copy** in section 4b replaces some D3.18 detail strings (for example "bound to your numeric Telegram ID" becomes "Only this account can control John AI"). The question texts stay exactly as pinned. | Plain voice | Presentation-only string edits in `onboard.py`, reported by the implementer |
| 6 | **Task titles are shown in the session's `/tasks` and `/why`** unless `PA_TELEGRAM_MINIMAL_REPLIES` is on; never in `status`, `logs`, the banner or pairing | A task list without titles is useless in the owner's own terminal; stays consistent with Telegram's switch | Confirm |
| 7 | **Unique-prefix run for read-only commands**; mutating commands need the full name | Typing speed without accident | None |
| 8 | **`pairing approve` asks `[y/N]`** naming the masked ID and bot, and says when an owner is already paired | A stranger can message the bot; approval is the only gate | None (the pending-request storage is D11.2's) |
| 9 | **History file excludes** `/approve`, `/correct`, `/reissue`, free text and any line with a code | Lines may carry nonces or personal text | None |
| 10 | **The term "suggestion"** instead of Telegram's "proposed / invitation" | Plainer for a first-time user | Optional follow-up: align `commands.py` and `new_task_notices.py` wording |
| 11 | **First-run card** is two paragraphs, not the one-liner; first line kept | Says why and what happens next | Update the D3.18 constant's tests only if they match the whole text |
| 12 | **`--json`** on five read-only screens | Scripts and tests | None |

Attribution (from the slice): each adapted Hermes function carries a module comment naming the
upstream file and commit `5938f04aacee521c07e6e896f68b9e33f33a3697`, plus the `THIRD_PARTY_NOTICES.md` row and
the `docs/upstream-reuse.md` entry. What this spec takes from Hermes is the colour gate in
`colors.py` (becomes part of `detect_profile`), the row and heading helpers of `status.py`, the
`check_ok/warn/fail/info` pattern of `doctor_report.py` and the closing command list of `setup_summary.py`;
everything else here is original to this project.

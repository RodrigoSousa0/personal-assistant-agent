# Slice TGUX — friendlier Telegram notices and one message for a catch-up

## Brief

| Field | Value |
|---|---|
| Package / tasks | TGUX (owner request, 9 Dec 2026); AD-30 language-neutral code text; D3.17 flood cap |
| Human owner / reviewer | Rodrigo; self-review by the orchestrator session |
| Base commit | `0de6db05` (`main`) |
| Branch | `slice/telegram-friendly` |
| Mode | fixture only |

**Goal (one sentence):** after a restart the owner gets one short summary instead of a burst of
new-task notices, and each single notice reads better on a phone, without a redesign.

**Owner's words:** "I got a bunch of notifications on telegram right now … improve the way the
text and tasks is sent on telegram, make it more user friendly, dont overdo it just improve it a
bit".

**Allowed paths:** `src/pa/channel/{new_task_notices,previews,phone_link,owner_text,telegram}.py`
and their tests.

**Forbidden in this slice:** schema or migration changes, action policy, approval tokens or
button binding, new dependencies, live calls, GPU runs.

**Acceptance behaviour:**

1. Three or more new tasks waiting in one pass go out as one summary (count, up to five titles with
   the due day, "+N more", `/tasks`, the phone list link when a phone is paired), with no buttons.
2. The summary covers every task it counts: later passes and restarts announce none of them again.
3. One or two waiting tasks still get their own notice with buttons.
4. A refused summary covers nothing and is retried; a channel that keeps refusing gets at most
   `MAX_ATTEMPTS` attempts an hour. The summary counts against the hourly cap.
5. A single notice leads with the kind and the title, then one code-only line (headline and due
   day), then where it came from ("From WhatsApp", a code-set provider name), then the phone link.
6. Minimal-reply mode sends no title: the code-only line of a notice (in either the new or the
   pre-TGUX stored layout) and only the count of a summary.
7. Approval requests, button tokens and their binding are unchanged.

## Implementer report

- Slice / branch / base: `slice/telegram-friendly`, base `0de6db05`.
- Files changed: `src/pa/channel/new_task_notices.py` (catch-up summary, cap and coverage),
  `previews.py` (new single-notice layout, `render_new_task_group`), `phone_link.py`
  (`phone_tasks_link`), `owner_text.py` (en and pt labels), `telegram.py` (minimal mode for the new
  layout and the summary); tests in `tests/unit/test_notice_styling.py`,
  `tests/integration/test_new_task_notice.py`, and the existing tests that pinned the old line order
  (`test_task_handles`, `test_briefing`, `test_telegram_buttons_fixes`, `test_end_to_end`,
  `test_flagship_join`, `tests/local/test_end_to_end_local.py`), plus one classification line in
  `tests/policy/test_local_owner_boundaries.py` for the new `connections` read.

### Why a restart sent a burst

No re-send bug was found. The new-task notice is idempotent: its intent key names the task and
revision, and the scan leaves out every task that already has a notice, so a restart or a second
pass does not send an old notice again. Migrations 047–049 only change `specialist_runs` triggers
and touch no action, notice or obligation row, so they did not bring tasks back.

The burst came from the design. The pass sent **one notice per new task**, up to the hourly cap
(10 by default), plus one "+N more" line. When `john run` restarts, the first sync of each source
catches up on what arrived while it was down. Triage turns that backlog into many tasks in a
minute, and each got its own message. Prepared-task notices for the new tasks could follow.

The fix is the catch-up summary (acceptance 1–4). It generalises the existing overflow line: the
same "covers everything created at or before it" rule, the same attempts bound, and one slot of
the cap.

### Message layout (synthetic examples)

Single notice:

```
✈️ Christmas in Lisbon
Suggested task · due 2026-12-20        (Telegram draws the date as the weekday and day)
From WhatsApp
[👍] [🗑️] [ℹ️]
```

Catch-up summary:

```
🆕 4 new things John AI noticed
✈️ Christmas in Lisbon · 2026-12-20
👥 Synthetic dinner · date unclear
📌 Renew the parking permit · 2026-10-30
📌 Return the library book · date unclear

/tasks
```

### Choices and limits

- **Buttons keep their symbols.** The brief suggested words ("Track", "Not needed", "Open").
  `BUTTON_LABELS` is symbol-only on purpose (D11.8 B.7: code does not guess the owner's language),
  and the brief also says code text stays language-neutral where it is now. They stay one symbol
  each; the owner can ask for words as a separate change.
- **The date stays a Telegram date span.** The text is ISO and the client shows the weekday and
  date in the viewer's locale ("Tue 22 Dec" for an English phone). No English weekday names in code.
- **Minimal mode** sends the code-only line, plain: a line cut from the middle loses its date span.
  It picks that line by where the bold title span is, never by the words, so a notice stored
  before this change (resumed as stored) still sends no title.
- **The summary has no buttons.** A tap could not say which of several tasks it means. `/tasks`
  and the phone link open the list, and each task keeps its buttons in `/tasks` and the app.
- `GROUP_MIN = 3`. The existing cap tests pass `group_min` high, so they still test the cap and the
  overflow line on their own.

### Self-review (adversarial)

- Approval binding: no change to `notice_buttons`, `new_button_token`, the tap handler or approval
  templates. The summary carries no buttons, so it holds no token.
- A burst never hides an approval request: the summary only covers obligations found by the
  new-task scan (`_WHERE`, template `new_task`). Approval requests (`approval_request`, sent from
  `pa.ops.prepare`) and prepared notices are separate actions on separate paths and are never
  counted, covered or suppressed by it.
- Logs: no new log line. The report counts only (`grouped` is a number).
- Text from sources: titles appear in the summary exactly as in the single notice (the owner's own
  private chat only). Minimal mode drops them, and the voice rewrite stays off for these templates
  in minimal mode.
- Language: the new labels are in the en and pt catalogues. No keyword lists or regexes over
  message text were added.

## Integration (orchestrator)

- Merged to `main` as the TGUX commits on top of `0de6db05` (`git log --oneline -3 origin/main`
  names them); pull `main` onto the laptop and restart `john run`.
- Checks run on the branch: `ruff check .` 0, `ruff format --check .` 0, `pyright` 0 (Linux and
  `--pythonplatform Windows`); `tests/unit`, `tests/policy`, `tests/contract` (9,329 passed after
  the two fixes, then the touched files again); targeted integration files `test_new_task_notice`,
  `test_task_handles`, `test_briefing`, `test_telegram_buttons`, `test_telegram_buttons_fixes`,
  `test_phone_link_notices`, `test_end_to_end`, `test_flagship_join`, `test_delivery_reliability`
  all passed.
- **Not run:** the full integration suite. The owner asked to skip it for time (9 Dec); CI on
  `main` runs it. `tests/local/test_end_to_end_local.py` was edited for the new line order but not
  run (real model, laptop only).

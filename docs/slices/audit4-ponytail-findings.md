# Audit 4 — findings 1–16 of the whole-repo audit of `main` at `d9a5a57`

| Field | Value |
|---|---|
| Package / tasks | v2.0 hardening after the fourth audit; AGENTS.md rules apply in full |
| Human owner / reviewer | Rodrigo ("Fix 1-16"); orchestrator reviews and merges |
| Base commit | `2870f79` on `integration/teacher-improvements` (same tree as `main` `d9a5a57`) |
| Branches | one per group: `slice/audit4-<group>-<name>` (named below) |
| Mode | fixture only. No live calls, no GPU, no real accounts |

Six area audits of `main` were verified finding by finding; these sixteen were confirmed in the
code, most reproduced offline. Each group is one builder in its own worktree. **Touch only your
group's paths**: groups run in parallel and must not share files. Every fix gets a test that fails
without it. Shared core types and `uv.lock` do not change. Group M is granted one migration.

**Check commands (every group):**

```powershell
uv sync --locked
uv run ruff check . ; uv run ruff format --check . ; uv run pyright
uv run pytest <your targeted tests and every test file of the modules you touched> -q
```

The whole suite takes about two hours here without xdist; the orchestrator runs it, sharded, on
the integrated commit. Builders run the tests of every module they touch and of its callers.

Commit messages: `Audit4-<n>: <imperative summary>`. No attribution lines, never `--no-verify`,
no `git stash` (the stash is shared between worktrees; use a WIP commit if you must set work
aside). Builders invoke the ponytail skill for the change and ponytail-review on their own diff.

---

## Group I — ingest (`slice/audit4-i-ingest`)

Allowed paths: `src/pa/db/sync.py`, `src/pa/connectors/gmail.py`, `src/pa/connectors/gmail_http.py`,
`src/pa/connectors/whatsapp.py`, `src/pa/connectors/calendar.py`, `src/pa/connectors/sync.py`,
`src/pa/db/jobs.py`, tests.

1. **A Gmail rebuild after a text-extraction change wedges Gmail.** Every Gmail message is
   revision `"1"` (`gmail.py:90`), and the store refuses a second content hash under one revision;
   `_publish_in` quarantines that as `conflicting_content` and counts it toward the breaker
   (`db/sync.py:632`). After an extractor change (it changes between releases) a rebuild re-reads
   the 90-day window: over 50 changed messages, or over 25% of the rows, roll back every run and
   the cursor stays `rebuild_required`. Make such a conflict on an immutable provider revision not
   trip the breaker (quarantined once, as a duplicate would be), or make the stored revision carry
   the extractor version so the new text is a new revision; pick the one that keeps the store's
   one-content-per-revision rule and the breaker's purpose (a mass provider fault) intact, and say
   why. Test: sync, change the extracted text of more than 50 messages, expire history, rebuild:
   the source keeps syncing.
2. **A WhatsApp or Calendar rebuild over the batch cap loops forever.** A rebuild stages
   everything it reads (`whatsapp.py:697` reads from the floor; `calendar.py:298` lists with only
   `timeMin`); over `SYNC_BATCH_MAX_ITEMS` the batch is abandoned with `budget_exhausted`, and
   `connectors/sync.py:161` hands over to a capped rebuild only for an INCREMENTAL batch, so every
   run repeats and nothing new is read. For WhatsApp the cursor never completes, so the bridge log
   is never scrubbed. Give both rebuilds the cut Gmail has (`gmail.py` around 563, "D3.20b S2"):
   keep the newest rows within the cap and record the coverage gap the way Gmail does; for
   Calendar a bounded listing (`timeMax`) is acceptable if it keeps a rebuild under the cap.
   Tests with a lowered cap for both: the rebuild completes and a later incremental run reads new
   items.
3. **A triage backlog stops calendar projection and intake** (`db/jobs.py:77-82`). With
   `DEFAULT_CAPACITY` jobs pending, `materialize_jobs` returns before routing anything, so a stored
   calendar event is not projected into `calendar_slots` for hours. Apply the capacity only to rows
   that would create a triage job; routes that create none (calendar, retraction) always proceed,
   and the watermark must still never skip a row that needs a job. Test with a lowered capacity.
4. **A whitespace-only text/plain part hides the HTML body** (`gmail_http.py:224`). Ignore plain
   parts that are blank after `strip()` before choosing plain over html. Test.

## Group K — chat calendar and task tools (`slice/audit4-k-chat-tools`)

Allowed paths: `src/pa/agents/chat_tools.py`, `src/pa/agents/chat_context.py`,
`src/pa/action_workflows/invoker.py` (only if `parse_when`'s change needs it),
`src/pa/memory/temporal.py` (only to add a shared sort key next to `last_day`), tests.

5. **A failed calendar delete can never be retried** (`chat_tools.py:975`). The delete's intent
   key has no message id, so after a clean failure (`known_not_sent`) every later delete links to
   the dead row and is refused until the event changes elsewhere. Key it per turn as create and
   move are (`control_connection_id`, `message_id`, provider id, etag). The etag still guards the
   write. Test: a refused delete, then a delete in a new turn, gets a fresh action that dispatches.
   Keep the existing behaviour for an `unknown` delete in the same turn.
6. **A date with no time becomes a midnight event or reminder** (`parse_when`, `chat_tools.py:263`).
   `datetime.fromisoformat("2026-12-10")` succeeds and becomes 00:00 Brussels for
   `calendar_create`, `calendar_move`, `_snooze`, the held snooze and the invoker. Refuse a value
   that has no time of day with a typed `invalid_input` that tells the model to ask the owner for a
   time (a structural check on the ISO text, not language). `_task_due` already handles date-only
   dues for tasks and must keep doing so. Tests for create, move and snooze.
7. **The outbox can send a chat write first, and the chat reports a failure**
   (`settle_calendar_action`, around `chat_tools.py:782`). When the chat's own `outbox.dispatch`
   is refused because the supervisor's `dispatch_approved` already claimed the `ready` direct
   write, re-read the action and report by its state (confirmed: done; unknown or dispatching: the
   unknown line), as `confirmations.dispatch_confirmed` does. Test at state level.
8. **Open tasks sort wrongly with a date-only due** (`chat_context.py:859`, `chat_tools.py:1042`).
   The key `o.due.end or o.due.start or o.created_at` sorts a day-only due by creation time. Use one
   shared key, soonest first (instant, else last day), undated last, as the terminal's `/tasks`
   (`cli/views.py` `_due_sort_key`) does, in both call sites. Test.
9. **Tool results are clipped to 600 tokens, not to the room left** (`MAX_RESULT_TOKENS`,
   `clip_lines`/`clip_shown`). Clip each result to the smaller of 600 and the room still free for
   results this turn (`state.result_room` less what earlier results used), as `chat_mcp.answered`
   does. Test: two large results in one turn stay within the room.
10. **Calendar move and snooze trust the model's date.** `owner_time()`/`owner_time_claim()` is used
    by create and task but not by `calendar_move` (around 904), `_snooze` (1161) or the held snooze
    (1427). Use it there the way `calendar_create` does. Test with a scripted model that sends a
    wrong ISO date for an owner message the resolver can read.

## Group M — memory privacy and forget (`slice/audit4-m-memory`)

Allowed paths: a new migration `src/pa/db/migrations/045_dropped_text_blanks_replies.sql`,
`src/pa/memory/conversation.py`, `src/pa/db/retention.py` (only to reuse `_erase_one` and
`_after_commit`), tests. The migration is granted to this group only.

11. **A stored reply keeps the text of a message whose text was dropped.** The 7-day drop only
    sets `source_events.body_ref = 'dropped'`; the triggers that blank replies citing a source fire
    on `retention -> 'erased'` or a retraction (migrations 025, 029, 039), so a reply that quoted the
    message stays in `conversation_turns` and `live_cited` still replays it to the model. Add a
    trigger on the drop (`AFTER UPDATE OF body_ref ... WHEN NEW.body_ref = 'dropped' AND
    OLD.body_ref IS NOT 'dropped'`) that does what migration 025's event-erasure trigger does for
    the turns citing that event (blank the reply, cancel an unsent notice), and make `live_cited`
    treat a dropped event as not live. Also handle rows already dropped before the migration (a
    one-time update in the migration). Extend the policy test that scans triggers if it lists
    them. Tests: a reply citing a message whose text is dropped is blanked and not replayed.
12. **Forgetting the owner's own chat does one checkpoint per message**
    (`ConversationLog.forget_all`, `conversation.py:1259`). Batch it like `retention.erase_chat`
    (one transaction over `_erase_one`, then one `_after_commit`). Test that counts checkpoints and
    manifest appends.

## Group O — ops and briefing (`slice/audit4-o-ops`)

Allowed paths: `src/pa/channel/status.py`, `src/pa/channel/briefing.py`,
`src/pa/appserver/views.py`, `src/pa/ops/install.py`, `src/pa/ops/prepare.py`,
`src/pa/ops/runtime.py` (only the outbox tick's use of the dispatch report), `src/pa/channel/`
notice rendering if a new fixed notice needs a home, the app's i18n only if the Today view shows a
new "more" count, tests.

13. **A forgotten source shows in every briefing** (`status.py:136-163`). Exclude forgotten
    connections from `read_status` (the repository's own rule: forgotten ones are hidden unless
    asked for). Test with a forgotten and a revoked source (revoked still shows: it needs action).
14. **The briefing and Today drop items past 12 silently** (`briefing.py` `_event_lines` and the
    `[:MAX_TASKS]` cuts; `views.py` `today`'s `[:12]`). Carry how many were cut and render a
    language-neutral "+N more" after each cut section in the briefing; expose the count in the
    Today JSON. If the app needs to show it, keep the app change minimal and rebuild the static
    output (then `npm run typecheck`, `npm test`, `npm run check-build`). Test with 21 events and
    15 overdue tasks.
15. **The uninstall helper gives up after a partial delete** (`install.py:1148-1157`). Inside the
    retry loop only stop early when the path became a link; `removable()` was decided once before
    the loop. Test with a locked file (or a fake rmtree that leaves the folder once).
16. **An approval near the end of its window can expire silently.** `dispatch_approved`
    (`prepare.py` around 1008-1034) counts an action that expired before the pass in `refused`, and
    the outbox tick (`runtime.py` around 3480) discards the report. Send the owner one fixed,
    code-rendered notice per such action ("that approval expired before it could go out; ask
    again"), through the normal notice path, once. Test: approve, let the window pass before the
    tick, the notice is queued once and the action is never sent.

## Out of scope

Findings 17–20 of the audit (the 500-character `PaError` message, the two due-day helpers, the
fullwidth `@` in the search scrubber, dead code) and the eight smaller ones left out.

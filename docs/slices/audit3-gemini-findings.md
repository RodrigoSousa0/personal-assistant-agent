# Audit 3 — the verified findings of the outside (Gemini) audit

| Field | Value |
|---|---|
| Package / tasks | v2.0 hardening after the third audit; AGENTS.md rules apply in full |
| Human owner / reviewer | Rodrigo; orchestrator reviews and merges |
| Base commit | `6cc28ef` on `integration/teacher-improvements` |
| Branches | one per group: `slice/audit3-<group>-<name>` (named below) |
| Mode | fixture only. No live calls, no GPU, no real accounts |

An outside audit of `main` at `9cf0f85` was checked finding by finding against `6cc28ef`. Only
the findings confirmed real are listed here; the ones found false or already fixed are not work.
Each group is one builder in its own worktree. **Touch only your group's paths**: the groups run
in parallel and must not share files. Every fix gets a test that fails without it (failure paths,
not restatements of the code). Shared core types, migrations, `uv.lock` and action policy do not
change in any group unless the group says so.

**Check commands (every group):**

```powershell
uv sync --locked
uv run ruff check . ; uv run ruff format --check . ; uv run pyright
uv run pytest <your targeted tests> -q
uv run pytest -q -p no:cacheprovider   # the whole offline suite before reporting
```

Commit messages: `Audit3-<n>: <imperative summary>`. No attribution lines, never `--no-verify`.
Builders invoke the ponytail skill for the change and ponytail-review on their own diff before
reporting.

---

## Group A — boundaries (`slice/audit3-a-boundaries`)

Allowed paths: `src/pa/web/extract.py`, `src/pa/connectors/neonize_bridge.py`,
`src/pa/mcp_client/registry.py`, `src/pa/mcp_client/service.py`, `src/pa/actions/outbox.py`,
`src/pa/connectors/calendar_write.py`, and tests for them.

1. **Self-closing hidden and script tags (finding 1).** `_Reader.handle_startendtag` only handles
   void tags, so `<div style="display:none"/>X</div>`, `<div hidden/>X</div>` and
   `<script/>X</script>` put `X` into the extracted text with `hidden_chars == 0` (reproduced).
   Browsers ignore the slash on a non-void tag. Treat a non-void self-closing tag as a start tag
   (void tags keep their current path). Test the four shapes, plus a void `<br/>` and `<img/>`.
2. **Unreadable exclusions fail open (finding 4a).** `_text_to_keep` uses
   `self._exclusions.chats`, which drops `ExclusionRead.readable`; at start-up the last good set
   is empty, so a damaged `excluded-chats.json` lets excluded chats' text into the bridge log.
   Use `read()` and keep no text when it is not readable. Check the other `.chats` use in the
   same file (around line 1329) for the same fail-open and fix it if it is one.
3. **A tool that becomes a duplicate stays on (finding 2).** In `Registry.apply_discovery`, an
   existing row whose descriptor hash is unchanged is skipped even when `gate_all` now refuses it
   (`duplicate_name` when a second, case-folded equal name appears). A refused result must move
   the row to `refused` with `enabled_at` cleared, whatever its hash. In `service.py`'s
   `verify()`, a call with `record_call=True` must find the tool `on` (today `off` passes; only a
   change during the call reaches it). Tests for both.
4. **Reconcile (finding 10).**
   - `Outbox.reconcile` does not check `_adapter_connection_problem(action, adapter)` the way
     dispatch does; refuse before `lookup` (the action stays unknown, typed failure).
   - The crash-recovery path that turns a `dispatching` row into `unknown` (around
     `outbox.py:390-416`) does not redact, unlike a dispatch that ends unknown: an approval
     request's one-use nonce, an owner answer, a reminder digest, a memory view or a calendar
     delete keeps its payload and preview for good. Redact there and when reconcile confirms,
     with the same rule `_forget_approval_nonce` uses (reuse it; change its parameter if needed).
     Mind that reconcile reads `action.payload` and refuses a redacted one: a redacted unknown
     action is never reconciled, which is the existing, documented behaviour.
5. **Write scope latched after re-consent (finding 11).** `SyncGoogleTokens._granted` is set
   from a refresh that returned read-only scopes and is never reset, so after
   `john google consent` grants writes again, writes stay refused until restart. Tie the latched
   value to the refresh token it came from; a changed stored refresh token drops it.
6. Delete `NO_WRITE_SCOPE_REPLY_PT` in `calendar_write.py` if it has no caller (grep `src` and
   `tests`).

## Group B — learned-workflow check (`slice/audit3-b-workflow-check`)

Allowed paths: `src/pa/action_workflows/check.py`, `src/pa/action_workflows/runner.py`,
`src/pa/action_workflows/distil.py` (read; change only if a shared helper belongs there), tests.

7. **The check indexes the wrong calls (finding 7).** `distil.used_calls` drops `skill` calls and
   renumbers, and stops at a flight search; the drafted steps are numbered on that list. But
   `check.recorded_inputs`, the loop in the check (`check.py` around 161) and the dry run
   (`runner.py` `recorded = list(request.recorded.calls)`) index the raw `trace.calls`. Any turn
   that viewed a skill before its first tool maps step 0 to the `skill` call and is rejected
   (`inputs_not_recorded` or a mismatch). Map steps to the same list distil numbered (the same
   prefix rule), in one place.
8. **A workflow that ends before an effect can never pass (finding 7).** A flight workflow ends
   with `STOP_BEFORE_EFFECT`; the dry run returns `RunStatus.STOPPED_BEFORE_EFFECT` and the
   check accepts only `COMPLETED`. Accept `STOPPED_BEFORE_EFFECT` when, and only when, the stop is
   the workflow's last step and every step before it matched.
   Tests: a trace with a skill view before the first call, and a flight workflow ending in a
   stop, both pass the check; a draft whose stop comes before its last step still fails.

## Group C — settings, time, facts, Windows (`slice/audit3-c-settings-time`)

Allowed paths: `src/pa/channel/telegram.py`, `src/pa/app.py`, `src/pa/appserver/views.py`,
`src/pa/channel/briefing.py`, `src/pa/obligations/reminders.py`, `src/pa/memory/travel_slots.py`,
`src/pa/ops/storage.py`, `src/pa/appserver/server.py`, tests.

9. **`.env` from the current folder only (finding 9).** `TelegramSettings()` (model_config
   `env_file=".env"`, used by `minimal_replies_setting` and any other construction) and
   `app._run_is_active` (`Settings()`) miss `<data_dir>/.env`, which `env_search_paths()` /
   the CLI's `settings_files` read. From another folder minimal replies turn off, and
   `john google consent` can miss a running personal `john run`. Read the same files the CLI
   reads. If `minimal_replies_setting` is copied in another module, keep one.
10. **Local day bounds (finding 12).** `views.today` takes `day_start + timedelta(days=1)` in UTC,
    and `briefing.build_digest` does the same for the daily window and `+ timedelta(days=7)` for
    the weekly one: on 25 Oct 2026 (25 hours) an event at 23:30 local is lost, on 29 Mar 2026
    (23 hours) the next day's first hour leaks in. End each window at the local midnight it means
    (`datetime.combine(day + n, time.min, tzinfo=zone).astimezone(UTC)`). Tests on both dates.
11. **A timed due ends at its end (finding 13a, the part left).** `_due_anchor` returns
    `due.start or due.end`, so `due_has_passed` and `snooze_survives` end a due with both a start
    and an end instant at its start. Date-only dues already end on `last_day`. Use the end
    instant when it is after the start. Test.
12. **Superseded travel facts (finding 13b).** `travel_slots.read_slots` never excludes facts in
    `fact_supersessions`, so a corrected or retracted destination or origin is still used for
    flight preparation. Exclude them as `memory_index.py` (around line 190) and
    `conversation.py` (around 1200) do. Test with a corrected destination.
13. **Localised Windows accounts (finding 15a).** `storage._ALWAYS_ALLOWED` is
    `("nt authority\\system", "builtin\\administrators")`; on Portuguese, French or German Windows
    `icacls` prints localised names and personal mode is refused. Resolve the names of the
    well-known SIDs `S-1-5-18` and `S-1-5-32-544` at run time (ctypes `ConvertStringSidToSidW` +
    `LookupAccountSidW`, with explicit `argtypes`/`restype`), keep the English names as a fallback
    when the lookup fails, and compare case-folded `domain\name`. The parser stays a pure function
    of the names it is given, so tests inject localised names (e.g. `AUTORIDADE NT\SISTEMA`,
    `BUILTIN\Administradores`).
14. **Slow start-up never announces (finding 15b).** `server.announce_when_listening` gives up
    after 100 × 0.05 s; a start-up over 5 s writes no `listening.json` for the whole run. Wait
    until `server.started` or `server.should_exit`, with no cap. Test with a slow start.

## Group D — evaluation and CI (`slice/audit3-d-eval-ci`)

Allowed paths: `src/pa/evaluation/verifiers.py`, `src/pa/evaluation/provenance.py`,
`.github/workflows/ci.yml`, `.github/workflows/release.yml`, `.github/dependabot.yml`, tests.

15. **Profile findings bleed across conditions (finding 16).** `verify_matrix` computes
    `audit_frozen_profile(...)` once per case and passes it as `extra_contamination` to every
    condition. A B-condition profile mismatch must contaminate the B conditions that share the
    frozen-profile contract, not C0; a profile on C0 must contaminate C0 only. Return the findings
    keyed by condition. Tests for both directions.
16. **CI (finding 17).**
    - Add a job to `ci.yml` that runs the app checks on Ubuntu:
      `npm ci`, `npm run typecheck`, `npm test`, `npm run check-build` in `app/`, with the Node
      version the app expects (`app/package.json` engines or `.nvmrc`, else the current LTS), and
      actions pinned the way the existing jobs pin them.
    - Add an `npm` entry for `/app` to `dependabot.yml`, in the style of the existing entries.
    - `release.yml` exports `requirements.lock.txt` without `--extra whatsapp` and without
      `--hashes`; `requirements/john.lock.txt`'s header shows how it is made. Match it.
    You cannot run hosted CI: parse every changed YAML file, and run the four npm commands locally
    in your worktree to show they pass.

## Group E — Python performance (`slice/audit3-e-perf`)

Allowed paths: `src/pa/appserver/chat.py`, `src/pa/memory/conversation.py` (only for a batched
read the chat route needs), `src/pa/db/retention.py`, tests.

17. **`/chat/turns` opens connections per citation (finding 18a).** Each citation calls
    `d.log.live_cited(...)` and `_label`, and each opens its own `store.db.reader()`: up to about
    2,000 connections per call, polled every 5 s. Read what one page needs on one reader
    connection (or one batched query per kind). Same output; a test that counts reader opens.
18. **`erase_chat` does one transaction, checkpoint and manifest append per message (finding
    18b).** Batch it: one transaction for the chat's bodies, one manifest append, one checkpoint.
    Keep the erasure order rules of `erase_event_body` and the module docstring (database first,
    manifest after, reconcile on open covers a crash between them) and keep it repeatable. The
    existing erasure and forget tests must still pass; add one for a many-message chat.

## Group F — app (`slice/audit3-f-app`)

Allowed paths: `app/` (source, tests, `package.json`, `package-lock.json`, `public/hyaline/`),
`src/pa/appserver/static/` (rebuilt output only), `THIRD_PARTY_NOTICES.md` (only rows of removed
packages).

19. **Erased turns from "Show earlier" stay visible (finding 14a).** `Chat.tsx` `merge()` keeps
    the first final turn it sees and `earlier` comes first and is never re-read, so a turn loaded
    with "Show earlier" stays `answered` after `/forget chat`. An `erased` turn must win over any
    other state, wherever it appears. Vitest test.
20. **Re-renders on unchanged polls (finding 18c).** `useResource` calls `setHeld` with a new
    object on every tick. Keep the old state when the data is unchanged (compare the JSON text),
    and memoise context values that are rebuilt per render if they are.
21. **Timers with nothing to count (finding 18d).** `useNow`/`useCountdown` run a 1 s interval
    even with no deadline (`""` while loading) or after it passed. No interval then.
22. **Unused packages and assets (finding 19).** Remove `animejs`, `class-variance-authority`,
    `clsx`, `tailwind-merge`, `qrcode`, `@types/qrcode` (grep first; they are used only in
    `app/design/hyaline` mock-ups, which are not built) and their `THIRD_PARTY_NOTICES.md` rows if
    any. Delete the 11 SVGs in `app/public/hyaline/` that nothing references (keep
    `logos/app-icon.svg`; grep `app/src`, `app/index.html`, CSS). `motion` stays.
    Rebuild (`npm run build`), commit the static output, and show `npm run typecheck`,
    `npm test`, `npm run check-build` and the Python `app` static tests passing.

## Group G — dead code (`slice/audit3-g-dead-code`)

Allowed paths: any `src/pa/` or `tests/` file **except** those owned by groups A–F above.

23. **Dead symbols (finding 20).** Verify zero callers (grep `src`, `tests`, `scripts`, `app`,
    `docs` code blocks and `__all__`) and delete: `ContextBufferState` and `PreparationState`
    (`core/models.py`), `staged_event_from_row`, `LeftReason`, `stale_cutoff`, and the unused
    import-time `_SCHEMA` JSON dumps in `skills/learning.py` and `workflows/distill.py`. A symbol
    with a caller stays and is named in the report. Remove a test only when it tests nothing but
    the deleted symbol. Do not merge the several `fold` helpers: they differ.

## Out of scope

- Replacing `motion`; the two 3,500-line modules; the 38 smaller findings Gemini did not list.
- Findings found false or already fixed: 3, 4b, 5, 6, 8, 13a (date-only), 14b, 14c, the
  `due_briefing` part of 12, and the ANTHROPIC env prefix of 20 (the MCP child inherits only the
  SDK's default variables plus the owner's named ones; the key is in the keyring).

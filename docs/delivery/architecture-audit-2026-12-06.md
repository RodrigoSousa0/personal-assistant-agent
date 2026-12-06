# Architecture audit, 6 December 2026 (before delivery)

Commit `6c94f77` (`integration/ux`). Four independent read-only reviews: boundaries and structure,
security and trust, reliability and data, code health and operations. Skills used:
engineering:architecture, engineering:system-design, engineering:tech-debt,
engineering:testing-strategy, ponytail-audit, ponytail-debt, ponytail-review,
vercel-react-best-practices (the security review was done by hand). The orchestrator re-read the
top finding of each review in the code; those are marked **checked**. Load assumed: one owner, one
`john run`, sometimes a terminal beside it, one GPU.

## What holds (verified by reading)

- No path from source text, a model, a third party or the network to an unapproved effect, a
  stolen owner identity or a replayed approval. Owner identity, the one-use approval (action +
  payload hash + nonce, button tokens), the direct-calendar exception with taint, the hosted-model
  guard, the web fetcher and the MCP launch rules all held.
- SQLite: one writer, foreign keys checked on every connection, WAL, `secure_delete`, no I/O inside
  any transaction (AST scan), gap-free migrations applied under the instance lock after a backup.
- Effects: atomic dispatch claim, hash re-checked at claim, crash recovers as `unknown`, `unknown`
  never retried, obligations close only on a receipt for the current revision. Hidden retries and
  redirects are off on every provider path.
- Model guards: the 6,144-token input cap on the wire, the episode budget, thinking set per role.
- Logging: 96 call sites, fixed text only; no tokens, bodies or prompts.
- CI on Windows and Ubuntu, pinned actions, lock drift test, build-hash check; log rotation,
  verified backup and restore, per-user autostart; en and pt complete (856 keys each).

## Findings to fix before delivery (small, contained)

| # | Area | Finding | Fix |
|---|---|---|---|
| S1 | Security, **checked** | The live browser and the sign-in window run Edge **without its sandbox**: Playwright adds `--no-sandbox` unless `chromium_sandbox=True` (`browser/driver.py:305`, `:745`). A renderer exploit on an approved site would run as the Windows user, next to the database and the Credential Manager | pass `chromium_sandbox=True`; fail closed as `source_unavailable` if Edge refuses; a policy test |
| S2 | Security, **checked** | `site_read` puts page text into the prompt raw (`agents/chat_tools.py:2204`); every other tool wraps third-party text in `untrusted()` or `strip_special`. Site items with invisible or control characters also become task titles unflagged | wrap title and course in `untrusted()`; reject Cf/Co/Cn characters in `build_leho_item`; a test with `<|im_start|>` |
| S4 | Privacy | Removing a site can leave its signed-in profile on disk: `rmtree(ignore_errors=True)` without the browser lock, after the row is deleted (`browser/sites.py:344-349`) | take the lock, delete the folder first and raise on failure, keep the row until it is gone; sweep orphan folders at start |
| R1 | Reliability, **checked** | A model call (the notice voice, on by default) runs **after** the dispatch claim and before the Telegram send (`channel/telegram.py:1967`). A crash in that window turns an unsent notice into `unknown`, never sent; a stop can hang on the model lock | rewrite the text before the claim, put it in the payload so the hash covers what is sent; `execute` only sends |
| R2 | Reliability | App setup jobs (recheck mail, backup, site sign-in) are daemon threads outside drain; a restart closes the store under them and can start a second browser on the same profile (`appserver/setup.py:296`) | refuse the restart while a setup job runs; `_drain` waits for them |
| R3 | Reliability | The watch read waits on the browser lock with no timeout, and that wait cannot be cancelled; a sign-in window (up to 600 s) blocks stop and restart (`browser/sites.py:184`) | `acquire(timeout=…)` on the watch path, `source_unavailable` "browser busy" |
| R4 | Reliability | A locked database (terminal beside `john run`) surfaces as a raw error; a busy settle leaves a confirmed send as `dispatching`, later `unknown` (`db/connection.py:23`, `actions/outbox.py:169`) | map busy on BEGIN to `source_unavailable`; retry only the database-only settle |
| R6 | Plan rule | Chat allows 3 structured-output repairs (`agents/chat.py:460`); AGENTS.md says at most two | `output=2` |
| R7 | Reliability | No attempt cap when an expired lease is taken again (`db/jobs.py:235-268`): a job that kills the process loops forever under the service | fail jobs at `attempt >= N` |
| T1 | Tests, **checked** | Browser time limits are widened only when `CI=true` (`tests/conftest.py:216`); locally the 1 s click bound flakes under load. `test_workflow_replay` sleeps real seconds against real bounds | widen always (tests that assert a bound set their own); patch the replay bounds small |
| D1 | Docs | `docs/operations.md` says backups are manual (they are scheduled); `THIRD_PARTY_NOTICES.md` describes Playwright as synthetic-only (AD-42 made it live) | correct both |

## Known limits to state at the defence (design, not today)

- **S3** The phone listener reopens on the home-network address on every private network once a
  phone is paired (campus, café). Pairing needs the QR secret, but the plain-HTTP device token
  (AD-39) is sniffable there. Next: bind the listener to the pairing network's fingerprint, or an
  owner toggle with auto-off.
- **S5** The live browser filters HTTP requests only; DNS prefetch and WebRTC from script on an
  approved site are not blocked. Next: `--host-resolver-rules` from the approved hosts and a WebRTC
  policy, tested against a local TLS server.
- **S6** Real redirects to a non-approved host are assumed, not tested; a site host that resolves
  to a private address is accepted at add time.

## After delivery (structure)

1. **No import direction.** 18 of 21 packages form one cycle, broken by function-level imports;
   `pa.db` imports `ops`, `ingest`, `memory`, `obligations`. Add a ratchet test that freezes today's
   cross-package edges, then extract a small `pa.platform` (config, secrets, logging, paths).
2. **State has more than one owner.** `db/jobs.py:121-131` creates watched-site obligations inside
   the repository; three modules `UPDATE actions` outside `pa.actions` with their own state lists
   (`channel/inbound.py:954`, `memory/owner_profile.py:72`, `ops/recovery.py:461`, **checked**).
   Inject projectors; one `cancel_and_redact` in `pa.actions` and a policy test.
3. **Text parsed back by regex.** The terminal rewords command replies by matching their emoji text
   (`cli/voice.py:611-720`); a typed outcome on `CommandResult` completes AD-38 R6.
4. **Duplicates.** Two terminal owner channels (`cli.local_channel`, `channel/cli.py`); `SetupHolds`
   re-implements `ConfirmationBook`; two learned-workflow stores (AD-25, AD-35); a second settings
   class in `telegram.py`; a generic private-file writer in the WhatsApp connector.
5. **Large modules.** `ops/runtime.py` 4,116 lines (`Supervisor`, 126 methods), `channel/telegram.py`
   3,164; split by job.
6. **Fixtures drift.** Nothing ties `app/src/api/types.ts` and the fixtures to the server; add a
   recorded-response gate (the memory slice adds the first one).
7. **Growth.** Jobs, runs, routes, attempts and turns are never pruned; add retention for
   operational history.
8. **Frontend.** One 479 KB chunk with the warning silenced; lazy-load Setup, Tools, Devices, Memory.
   52 tool screenshots (5.5 MB) are committed under `.playwright-mcp/`.
9. **Hardening.** A second factor for effect approvals (WebAuthn or the phone's signature), device
   token expiry, MCP servers and Edge in a restricted token, signed release tags, more security
   headers, exact pins for Playwright and neonize, `pytest-timeout`.

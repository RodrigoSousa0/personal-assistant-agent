# D1–D3 verification and remaining work

Audit date: 24 October 2026. Authority: the entire imported [BigBrain planning bundle](../plan/source-index.md),
especially backlog D1–D3 and development-plan section 24. This audit separates completed fixture
implementation, current test evidence, historical measurements and missing live acceptance.
It does not reassign Andrei's source/storage packages to Rodrigo.

## Evidence gathered

- Fresh `uv sync --locked` succeeded. Targeted D1–D3 verification: **432 passed, 1 skipped in
  108.10 seconds**. The skip is the POSIX permission-bit check on Windows.
- Fresh fixture-mode doctor with model loading passed on 24 October: Python 3.12.13, tzdata
  2026.5, SQLite 3.53.1, **Ollama 0.40.8**, 8,192 loaded context, 100% GPU / 3.4 GB, only the
  agent model resident. It used a new temporary synthetic directory and disabled `.env` loading;
  it did not inspect a personal runtime directory or test personal admission.
- Tests cover contracts/time/money/hash, settings/doctor, protected-store admission with mocks,
  source erasure, owner isolation, durable queues, fixture source/clock/window behavior and real
  in-process MCP discovery/call. Job tests include **1,001 and 10,000 events**, capacity draining,
  interruption rollback and atomic watermark publication.
- The existing five local-model regression checks passed in this session (27.23 seconds).
  D5's separate real-model delegation/MCP episode also passed (8.28 seconds); that is additional
  bounded functionality, not the missing 30-minute workload or live-provider evidence.
- Source inspection found only `connectors/base.py` and `connectors/fixture_chat.py`. There is
  no Gmail, Google Calendar or live WhatsApp adapter, provider cursor/batch publication service,
  real approval dispatcher or sent-echo ID repository. Proposed file paths in the backlog are
  not implemented files.
- No remote is configured. Windows/Ubuntu CI is configured, but no hosted run was observed.
  Andrei's joint contract/schema review has not been recorded.

## D1 — decide what runs and connects

| Task | Verified state | Evidence / exact remaining gate |
|---|---|---|
| D1.1 | Partial | Repo, ownership, demo direction and feature ledger exist. Remaining human capacity and teacher acceptance have not been verified; proposal acceptance is not inferred from implementation. |
| D1.2 | Complete for the local fixture runtime | Locked Python/Pydantic AI/FastMCP environment, actual MCP discovery/call and structured local output work. Current gate refresh is recorded in delivery status. |
| D1.3 | Partial measurements | Context/thinking probes from 22 October document truncation and the chosen 8k profile. No 30-minute representative workload, full vision/tool workload, peak-VRAM/TDR stability record or optional embedding comparison exists. |
| D1.4 | Fixture coverage only | Per-operation source table below. No selected live accounts, OAuth lifecycle or verified provider principal/resource scope. |
| D1.5 | Fixture gate implemented; personal admission unverified | SecretStore/StorageGuard fail closed and synthetic retention tests pass. The last real encryption probe reported protection=0 on 22 October; this is historical, not a fresh personal-device certification. Credential Manager round trip, real root ACL/encryption, browser/session admission and derivative/restore gates remain owner work. |
| D1.6 | Partial | Sanitized runtime/source reports and the primary local 8k profile exist. Full source admission, workload-based recalibration, available human capacity and pre-pilot retrieval/profile freeze remain open. |

## D2 — durable fixture foundation

| Task | Verified state | Evidence / exact remaining gate |
|---|---|---|
| D2.1 | Complete | Installable locked package and working fixture CLI; no credentials required. |
| D2.2 | Fixture contracts complete; shared review pending | Trusted owner, UTC/date-only/money/hash/error records and newer-schema refusal are tested. Later action/capability/effect contracts and joint review are not silently credited. |
| D2.3 | Fixture store/queue complete | Foreign keys, generation fencing, dedupe, short writer transactions, rollback and bounded 1,001/10,000-event draining pass. Provider staging/cursor publication is a separate missing D3.1 path. |
| D2.4 | Fixture admission and source retention complete | Explicit modes, fail-closed secret/storage seams and tombstone/erasure tests pass. Actual personal admission and complete future derivative/backup restoration acceptance remain unverified. |
| D2.5 | Complete | Real/virtual/replay clocks, source→job fixture CLI, repeat-run dedupe and process lock/restart tests exist and pass. |
| D2.6 | Partial | Locked install, local foundation assertions and CI configuration pass. No hosted CI result or joint schema review; therefore the entire D2 package is not marked complete. |

## D3 — source adapters and owner authentication

| Task | Verified state | Evidence / exact remaining gate |
|---|---|---|
| D3.1 | Not implemented beyond foundation seams | Event generation/dedupe/watermarks exist; provider staging, atomic provider cursor publication, query-scoped cursors, authoritative revision ordering and competing-batch recovery do not. |
| D3.2 | Synthetic selected-chat path complete; live path missing | Fixture receive/selection/handles/timestamps/edits/deletes and bounded windows are tested. No live WhatsApp adapter, paired test account, reconnect/history acceptance or persistent sent-echo suppression. |
| D3.3 | Not implemented | No Gmail adapter, history/catch-up or expired-cursor rebuild. Gmail remains read-only under the project boundary; no send capability is credited. |
| D3.4 | Not implemented as a provider adapter | Typed synthetic schedule facts/repair are D4/D5 evidence. They do not prove Google Calendar sync, recurrence/exception expansion, occurrence identity, ETag write/readback or complete availability coverage. |
| D3.5 | Authentication/router complete; command execution partial | Exact owner/channel/flags/nonce/hash parsing and ambiguous/replayed/injected command rejection are tested. The fixture prints recognized commands; status/tasks/why/pause/approval dispatch are not fully wired. D4's typed correction API is not a completed transport command flow. |
| D3.6 | Not started; depends on D6 and owner session | No live receive plus approved controlled reply/Calendar write/readback/restart acceptance. Do not connect accounts or send/write to manufacture this evidence. |

## Per-operation source status

| Source / operation | Status | Observed boundary / next step |
|---|---|---|
| WhatsApp-like selected-chat receive, revision metadata, owner routing | `fixture_only` | Synthetic adapter and tests; live test-account probe remains owner work. |
| WhatsApp send/echo/readback/reconnect | `not_checked` | No live adapter or D6 gateway/sent-ID integration. |
| Gmail read/history/expired cursor | `not_checked` | Adapter absent; owner OAuth/scopes/provider identity probe required. |
| Gmail send | `blocked` | Outside current read-only authorization. |
| Calendar read/sync/recurrence | `not_checked` | Provider adapter absent; synthetic fact/repair tests are not sync evidence. |
| Calendar approved write/readback | `not_checked` | D6 exact approval/If-Match/receipt and owner session required. |
| Leho browser read | `fixture_only` | Actual browser over intercepted synthetic course page; no API/feed substitute. |
| Bank eligibility/read | `not_checked` | No eligible production route/account probe. No payment capability exists. |
| Flight observed offers | `fixture_only` | Actual intercepted browser; outbound single-passenger route/date/price checks. |
| Live flight-site smoke | `blocked` | No permitted target or verified hostile-page egress isolation; exact blocked report, no attempted live request. |

## Concrete continuation for Andrei

1. Review shared records/migrations together; keep one schema owner and fixture-only mode until
   personal admission passes. Preserve existing owner-commitment and no-resurrection safeguards.
2. Implement D3.1 staged provider publication/cursor contract before live sync. Reuse the existing
   durable job range/watermark logic; do not replace the tested foundation.
3. Add selected WhatsApp, Gmail read and Calendar read adapters with authoritative revision and
   occurrence identity, expiry/reconnect tests and explicit freshness/errors.
4. Wire trusted command execution and persistent sent-echo suppression through D6. Approved
   writes/readback remain a distinct later acceptance, never inferred from receive/routing tests.
5. Run owner-present source/storage probes and the missing D1 workload before claiming the full
   packages or G0/G1/G2 complete. Record actual outputs, not planned commands.

This is a verification report, not a claim that the project is ready for personal/live use.

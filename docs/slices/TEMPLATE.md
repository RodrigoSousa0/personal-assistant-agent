# Slice <ID> — <short name>

Copy to `docs/slices/<ID>.md` (e.g. `D2.3-event-job-store.md`). The orchestrator fills the brief;
the implementer appends the report; the reviewer's verdict and the integration result go last.
Keep it synthetic: no personal data or hidden gold in a brief.

## Brief

| Field | Value |
|---|---|
| Package / tasks | e.g. D2.3 (backlog), plan sections cited |
| Human owner / reviewer | Rodrigo or Andrei (accountability), reviewer |
| Base commit | `git rev-parse HEAD` of `main` when briefed |
| Branch | `slice/<task-id>-<name>` |
| Mode | fixture only · live read (owner present) · live write (after D6 only) |

**Goal (one sentence):**

**Allowed paths:** files and folders the slice may create or change.

**Frozen contracts consumed:** `src/pa/core/...` names and versions; do not change them.

**Forbidden in this slice:** e.g. schema changes, new dependencies, live calls, GPU runs.

**Acceptance behaviour** (each item must map to a test):

1. …
2. Failure case: … (from plan §14 / §24.8 / backlog "checks that expose errors")

**Check commands:**

```powershell
uv run ruff check . ; uv run ruff format --check . ; uv run pyright
uv run pytest <targeted tests> -q
uv run pytest -q
```

**Evidence required:** test names, command output, any probe or fixture output IDs.

**Out of scope / follow-ups:**

## Implementer report

- Slice / branch / base → head commit:
- Files changed:
- Contracts consumed / changes requested:
- Commands run (real output tails):
- Acceptance evidence (item → test):
- Failure cases covered / not covered:
- Limitations, assumptions, open questions:

## Review

- Verdict: approve · changes required · blocked
- Findings (severity, file:line, failure scenario, fix):
- Verified vs assumed:

## Integration (orchestrator)

- Merged as commit:
- Checks on the integrated commit (incl. `-m local_model` if the slice touches model calls):
- Ledger updated (`docs/delivery/status.md`): human minutes, AI elapsed, GPU time, provider waits

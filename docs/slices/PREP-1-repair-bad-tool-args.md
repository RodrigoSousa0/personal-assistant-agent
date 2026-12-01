# Slice PREP-1 — repair bad read-tool arguments

## Brief

| Field | Value |
|---|---|
| Package / tasks | Flagship regression fix; no backlog task |
| Base commit | `adfc076` of `integration/teacher-improvements` |
| Branch | `slice/prep-1-repair-bad-tool-args` |
| Mode | fixture only |

**Goal:** one malformed model-written argument to a read tool must not end a preparation.

**Allowed paths:** `src/pa/mcp_servers/context.py`, its tests, this file.

**Acceptance behaviour:**

1. A bad `calendar_busy` window comes back to the model as a fixed repair (`ModelRetry`); the
   model calls again and the preparation completes.
2. Three malformed calls end typed `invalid_input`; at most two repairs, no loop.
3. `PERMISSION_DENIED`, `BUDGET_EXHAUSTED`, `SOURCE_UNAVAILABLE`, `stale_revision` and untyped
   faults stay terminal.
4. The repair text holds no source or model text.

## Implementer report

- Change: `PinnedContextToolset.direct_call_tool` raises `ModelRetry` for an `INVALID_INPUT`
  that a tool with arguments (only `calendar_busy`) raised, while `repairs < MAX_REPAIRS (2)`.
  Message: the tool's own fixed text plus a fixed format hint. `max_retries` of the toolset
  goes 0 to 2 (`ToolsetTool.max_retries = toolset.max_retries`, `mcp.py`; the tool manager
  raises "exceeded max retries" when `ctx.retries[name] >= max_retries`, `tool_manager.py`
  `_check_max_retries`). The toolset's own `repairs` counter is the real cap, so the third bad
  call raises a typed `PaError(INVALID_INPUT)` and the framework's untyped
  `UnexpectedModelBehavior` is never reached. Tool-call cap (4), specialist request limit (6)
  and episode budget are unchanged and still count each repair turn.
- Tests: `tests/contract/test_context_mcp.py` (repair, cap, terminal categories, no echo),
  `tests/integration/test_calendar_specialist.py` (runtime repair completes; three bad calls
  end `invalid_input`; the 31-day test now uses a model that survives a repair turn).
- Date context finding: the specialist is NOT given the current date or the source message's
  timestamp and zone. Its request is the prompt "Prepare the pinned next step.", fixed
  instructions with no date, and a payload of `domain`, `sources` (`id`, `text`, optional
  `origin`/`flags`) and `facts`. A relative "Christmas" therefore has no year anchor, which
  explains 2025. Prompts not changed (needs a measured decision).
- Limitations: repair applies to `calendar_busy` only (the only tool with model arguments).

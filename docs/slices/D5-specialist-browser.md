# D5 — scoped specialist and named browser reads

Updated 24 October 2026. Root/integration owner: Rodrigo. User authorizes D4 and D5 completion
and GPU use; only the integration owner runs local-model checks, one at a time.

## Contract and scope

Authority: repository plan snapshots, especially backlog D5.1–D5.5 and development-plan section
24. Shared types live only in `pa.core.models`; schema 008 claims specialist requests. D4.7 owns
slot computation, D6 owns all external effects. The phase is always local preparation.

Two independent workers consume root commit 0153f16 plus later root contract fixes. Browser
worker owns `browser/`, `sim/browser/`, browser contract/policy tests. Runtime worker owns
`agents/runtime.py`, `agents/role_tools.py`, `mcp_servers/context.py`, its workflow tests and
the D5 fixture command after the D4 CLI is committed. Neither edits core/schema/policy/lock.

Browser seam: `FixtureBrowser(profile_dir, clock, *, fixture_html=None, executable_path=None)`;
async `search_flights(FlightSearch)` / `read_leho()` -> `BrowserReadResult`. Fresh dedicated
fixture profiles only. Intercept exact code-built synthetic GET URLs; no browser request may
reach a real origin. Block WebSockets, downloads, popups, service workers, arbitrary/private
URLs and query exfiltration. Cap steps, wall time, snapshot and result count. Named selectors,
bounded accessibility snapshot, screenshot fallback if needed. The model never receives a URL,
eval, shell or unrestricted query tool. `rank_offers` checks observed route/date/currency/
price/stops/duration and ranks deterministically. Missing dates/airports remain unknown. Leho
uses the browser only. D5.4 permits an exact live blocked report; this session does not authorize
connecting accounts or bypassing browser egress gates.

Runtime seam: a service `prepare(ctx, handoff: SpecialistHandoff)` returns a
`SpecialistPublication`. Construct an orchestrator Agent whose only delegation tool invokes a
separately constructed specialist Agent. The specialist must actually discover and call the
bound first-party MCP read server. Static server/name/descriptor/transport pins reject changes;
closures bind trusted owner and canonical bounded context with no owner/URL/query parameters.
MCP server cannot grant tools or write facts. Record negotiated protocol and actual tool calls.

Build current context via ContextBuilder; never trust caller-supplied selections. Handoff pins
owner, epoch, obligation/revision, selected sources/cutoff, domain and read-tool set. Validate
browser observations against their staged canonical source before admitting observed offers.
Schedule inputs pin current canonical facts and sources; output slot is code-computed.

Reuse EpisodeRepository for the handoff's existing source job: nested roles, tool turns,
structured repairs and resumes share its counters. Schema 008 gives an exclusive pending claim
per owner/episode. Reserve a call before request, update elapsed time even on failure; a crash
without completed output fails closed. Retries are disabled. Cap MCP/tool loops and count the
complete SDK request including tools/output schema through the existing wire guard. Do not
weaken OutputGate (its fixed ContextDraft contract remains separate).

Before releasing anything, validate cited source subset, retained/current generations and
canonical fact pins; persist through PreparationService plus final epoch/revision fence in the
same short writer transaction. No model/network/browser I/O inside a transaction. Persist only
bounded outputs; context epoch change purges output_json and invalidates preparations. Identical
completed replay reuses output with no new model calls; changed or invalidated request cannot
resurrect output. An assignment/booking remains open.

## Acceptance and counterexamples

- Changed meeting and study/admin deadline: unprompted selected sources create obligations,
  context is retrieved, separate specialist + real MCP run, sourced legal proposal or explicit
  missing-context result. Correction/cancellation invalidates prior output and reminder intent.
- Travel retains typed observed offers and exact route/date/currency checks; tentative dates,
  no airport/results, changed calendar/fare and hostile page never invent a bookable option.
- Wrong owner, forged context/schedule/browser pins, stale revision, forget during inference,
  descriptor mutation, arbitrary tool call, duplicate request with changed payload, concurrent
  episode request, crash and cumulative budget exhaustion all fail closed.
- Offline FunctionModel/TestModel suite; root alone runs GPU regression and representative D5
  local-model delegation/MCP checks. Live site status is separately blocked with exact reason.

## Proof and continuation

Root verifies worker diffs, integrates, runs four checks plus local-model queue, and obtains an
independent whole-branch review. Delivery status records exact integrated commit/results. Full
project G1/G2 and actual notice/Calendar receipt remain D3/D6 dependencies, not D5 credits.

# D5 completion and teammate handoff

Updated 24 October 2026. Rodrigo owns this package. Andrei retains shared contract/schema review
and his paused source, delivery, data and evaluation packages. The complete shared design and
D1–D11 backlog are in [the portable plan](../plan/README.md).

## Acceptance map

| Task | Required behavior | Implementation seam |
|---|---|---|
| D5.1 | Orchestrator invokes a separate specialist; pinned context, narrow reads and one cumulative budget | `agents/runtime.py`, `agents/role_tools.py`, `mcp_servers/context.py`; actual protocol discovery/call trace, not a function relabelled MCP |
| D5.2 | Named browser workflow; origin, redirect, download and step boundaries | `browser/driver.py`; real installed Edge with intercepted synthetic origins and dedicated profiles |
| D5.3 | Typed sourced result, known/unknown facts, constraints, next step and stop reason; observed offers checked/ranked | Shared core records, `browser/flights.py`, specialist result publication |
| D5.4 | Permitted live read smoke or exact blocked report; browser-only Leho seam | `live_smoke_status` reports no permitted target/verified hostile-page egress isolation; `browser/leho.py` reads synthetic browser DOM |
| D5.5 | Changed meeting and study/admin deadline reuse source→obligation→context→preparation; correction/cancellation/missing context | Executable D5 fixture and integration tests; D6 still owns actual delivery and effects |

The implementation brief is [D5-specialist-browser](../slices/D5-specialist-browser.md).
The independent browser review covers dedicated profiles, exact GET origin/query matching,
redirect/private targets, WebSockets, popups, service workers, downloads, snapshots and time caps.
The parent reproduced and fixed stale observation reuse after a missing-input request and
unsupported group-price ranking. Single-passenger outbound fares are the supported fixture;
round-trip/group requests explicitly abstain. BRU and LIS have named departure time zones.
Restrictions and availability uncertainty remain attached to every observed offer.

## Browser and live status

Read [the browser fixture guide](../../sim/browser/README.md) before changing the mock site.
`FixtureBrowser(profile_dir, clock)` exposes `search_flights(FlightSearch)` and `read_leho()`.
It never exposes URL, shell, eval or unrestricted HTTP tools to a model. Profiles are separate
for flights and Leho. Tests use fresh synthetic directories; never point it at a user profile.

The real browser checks require the installed Edge executable on Windows. They skip elsewhere;
such skips are not browser acceptance evidence. Browser routing is an application boundary,
not process/DNS/WebRTC isolation. No live flight/Leho request or account connection was made.
The exact D5.4 result is **live blocked**, with the missing target/egress conditions stated in
the typed result. No automatic retry or less-restricted live fallback exists.

## Runtime rules

The runtime must rebuild context from canonical services; caller-supplied handoff records are
pins, not authority. Model output supplies an explanation and cited IDs only. Code supplies
legal slots, validated observed offers, owner identity, budgets and publication decisions.
The first-party MCP tools bind trusted context and have no owner or arbitrary query argument.
Server, transport, tool names and descriptors are checked against a code-owned registry.

Every nested request uses the episode attached to the existing source job. A pending claim
prevents parallel requests for that episode. Call reservations survive interruption; counters
never reset on delegation or replay. Complete SDK requests include tools/output schemas in the
6,144 input cap, with thinking explicit and hidden retries disabled. A pending interrupted
request cannot be silently attempted again. Completed identical replay reuses retained output.

Results are local preparations pinned to owner epoch, source/fact revisions and obligation
revision. Correction, cancellation or forget clears stale buffers. A successful preparation
does not complete an assignment, deliver a notice, change Calendar or book travel.

## Verification and continuation

Use the repository's four standard checks and separate serialized `local_model` tests. Root
records exact integrated results in [delivery status](status.md); worker branch results alone
do not establish completion. Runtime/MCP review and combined acceptance are the current next
steps while this document is being assembled.

D6 must re-read provider revisions and feasibility, get exact owner approval, dispatch through
the gateway and verify receipts before applying a schedule proposal. Live source/storage gates,
FR-8's promised travel trace, D7 personalized-skill validation and D8/D9 freeze/experiments remain
separate. No project-wide G1/G2 completion or model performance result follows from these fixtures.

Rollback: disable the affected specialist/browser caller without disabling source intake or
canonical memory. Schema 008 is forward-only; old code refuses it. Recreate fixture databases;
future personal upgrades require a verified backup that cannot resurrect erased content.

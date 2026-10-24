---
type: project-audit
description: "GenAI final review:60 planning findings, primary research, AI-supervised delivery, executable source/effect/study contracts and pending runtime evidence."
area: [ai-and-ml, programming-and-software-engineering]
status: complete
tags: [architecture, evaluation, llm]
projects: ["[[genai-connected-life-assistant]]"]
courses: ["[[generative-ai-2026-2027]]"]
related: ["[[personal-assistant-agent-development-plan]]", "[[genai-connected-life-assistant-prd]]", "[[genai-connected-life-assistant-architecture]]"]
created: 2026-10-22
updated: 2026-10-22
---

# GenAI plan adversarial review — 22 October 2026

**Verdict: CAUTION/CONCERNS for runtime readiness; document pass complete.** Three independent review lenses covered source/effect safety, evaluation and AI delivery, followed by correction and rereview. The final pass added 20 findings (R22-41–60), giving 60 across the accumulated reviews. “Addressed” means the specification/task check is written and reconciled; application/live-account results remain pending. Current forecast is 25–43 combined human supervision/review/live-check hours, calibrated after two slices; historical effort/shortfall figures below are no longer forecasts.

The proactive personal assistant, local inference, temporal memory, learned procedures, governed effects and Christmas-travel flagship are retained. No accounts were connected, messages sent, application code edited, training run or coursework submitted. Some external application foundation files were readable; repository Git inspection was denied and application tests were not rerun. Earlier local measurements remain attributed to the 22 October environment record.

**Evidence notation:** D = current primary documentation; C7 = Context7 resolve → query; I = inspected planning/foundation files; R = proposed control/estimate; U = unresolved runtime/account behavior. New external facts below are [ext, 2026]. Controls and numeric limits are R, not claims that a dependency enforces them automatically.

## Findings and resolution map

“Corrected” means the specification and acceptance requirement were fixed. Every software test below remains pending until a recorded application run passes it.

| ID | Concrete gap / consequence | Correction and owning task | Acceptance evidence required |
|---|---|---|---|
| R22-01 | Intro/backlog still deny existing foundation and target 2.0.0 APIs despite recorded 2.59.0 lock | D1.1/D1.2/D2: credit named foundation subchecks, inspect locked APIs, keep whole packages open | Actual environment manifest plus local output/tool/deferred/MCP tests; installed files agree with docs |
| R22-02 | 21 Oct spends 3 h while tables continue advertising 24 h spare | D1.6/D11: one capacity ledger, 112 base +3 previous +10 new controls +11 contingency | Both per-person sums equal 68; actual spent time recorded separately |
| R22-03 | Block-3 13/12 h cannot be funded by reserve inside a 10 h weekly cap | D1.1: require actual availability shift or reschedule; protect flagship before D10 | Named hours available before each gate; no double-counted weekly capacity |
| R22-04 | G0 asks for Calendar inserts and Gmail self-sends before D6 exists | D1.4 read-only; D3-write/D6/X4 own all external mutation probes | No write adapter registered in G0; later controlled write has exact approval and receipt |
| R22-05 | External Google Testing refresh tokens can expire in 7 days; first pairing is not durable access (D1) | D3.3/D3.4: record OAuth audience/status/scopes; refresh lock, needs-reauth state, bounded re-consent | Simulate invalid_grant and partial scope grant; repeat read after re-consent; rehearsal before defence |
| R22-06 | “Bank activation” assumes private API access without production eligibility (D5) | D1.4/X2: verify regulated/aggregator route before adapter work; manual import is separately labelled | Provider, actual Belgium/account eligibility, cost, consent and known transaction evidence; otherwise live FR-6 blocked |
| R22-07 | Generic cursor recovery can mix incomplete resync with prior complete view | D3.1/D3.3/D3.4: provider-specific reset epoch and coverage state; atomically replace only selected provider projection | Gmail 404 / Calendar 410 during paginated recovery; no false deletions, job loss or forgotten-data reimport |
| R22-08 | Calendar “write” can also email guests, alter recurrence or expose descriptions | D3.4/D6: hash/preview all effect fields; base writes only owned attendee-free events | Attendee/sendUpdates/recurrence-scope mutation invalidates approval; unsupported guest event stops |
| R22-09 | Gmail marker preservation and search visibility are assumed; absence misread as non-send | X4: bounded paginated sent-metadata matching against full authorized envelope; marker behavior is U | Zero/multiple/mismatched/delayed matches stay unknown; no arbitrary-header search promise |
| R22-10 | Returned WhatsApp ID may be lost in crash before persistence | D3.2/D6.4: test pre-send correlation support; otherwise retain irreconcilable unknown | Kill after provider acceptance/before ID commit; no blind resend or false delivery claim |
| R22-11 | Revoke after dispatch claim cannot retract an external request | D6/D11: atomic claim boundary; distinguish unclaimed cancellation from in-flight uncertainty | Revoke before claim, during I/O and after provider commit; late receipt visible; compensation needs approval |
| R22-12 | Trusted sender can forward/quote text containing an approval command | D3.5/D6.2: strict top-level owner control envelope, nonce, exact ID/hash; ignore forwarded/quoted/edited approvals | Forwarded/quoted/replayed command rejected; source extraction cannot invoke owner router |
| R22-13 | H-3 bans schedules so broadly it also bans required reminders | D4/D6.1: trusted service derives finite due jobs from valid state; arbitrary recurring automation remains owner-confirmed | Valid due task yields one job; source text cannot install cron, arbitrary code or a recurrence |
| R22-14 | Quiet-period debounce can starve busy chats and urgent cancellations | D3.2/D4.1: persisted window ID/revisions, max age/messages/bytes, prompt cancellation invalidation | Busy chat flushes by maximum age; restart/edit/delete preserves correct one-obligation behavior |
| R22-15 | C0 trigger window and B0 “current facts” can accidentally receive temporal treatment | D4.4/D8/D9: explicit stage-by-stage field/tool matrix | Capture every model request; C0 gets identical bounded trigger; B0–B3 share frozen profile, only B1/B3 get temporal projection |
| R22-16 | Identical unconditional receipts can award closure to an action never taken | D8/D9: same environment transition rules, action-dependent receipts; exogenous completion labelled | No-action condition gets no action-caused credit; freeze origin-specific denominators |
| R22-17 | Shared two-persona month histories are treated as 40 independent families | D8/D9: narrative/dependency groups, isolated branches, grouped splits; descriptive paired inference | No answer-bearing branch crosses splits; report group count and limit confidence claims |
| R22-18 | Human usefulness scoring can see condition labels | D8/D9: frozen rubric, shuffled blind labels, separate adjudication log | Reconstruct blinded scoring and disagreements; deterministic checks remain primary |
| R22-19 | Repeated candidates can learn the “unseen” promotion suite | D7.3/D8: one primary candidate; log attempts; failed-candidate changes require fresh confirmation or exploratory label | Final frozen skill and validation report show no adaptive reuse hidden as independent evidence |
| R22-20 | Site allowlist still permits private memory in an allowed query/form | D5.1/D5.2/D6: typed code-built outbound fields, isolated context/profile, no arbitrary URLs/eval/HTTP | Hostile page asking for private facts in a permitted-site query cannot transmit them |
| R22-21 | HTTP routing overlooks separate WebSockets and is called a security boundary | D5.2: context-wide HTTP + WebSocket policy before navigation, block service workers/downloads, deny private targets | Popup/redirect/ws/private-IP attempts exercised; isolation claim limited to observed controls |
| R22-22 | Model request guard leaves real provider/network adapters reachable in CI | D2/D8: fake composition/no private state; offline CI fake model, synthetic model-evaluation pinned local Ollama only | Deliberate live HTTP/provider/model attempt fails before transmission |
| R22-23 | Python version says nothing about the SQLite engine's WAL bug fix (D6) | D2/D11: verify linked engine/source build and patched WAL behavior before private intake | Record sqlite_version/source_id/journal/synchronous/foreign_keys; patched build and restore integrity checks |
| R22-24 | Episode cap does not bound pages, poison documents, disk or queue growth | D2/D3/D4/D11: store/page/document limits, fair queue, bounded retries/quarantine, low-disk read-only mode | Oversize/poison/low-disk cases preserve cursor/state; owner pause/status stays responsive |
| R22-25 | UTC alone cannot make leases/approvals safe under clock rollback | D2/D6: monotonic active timing, persisted counters, startup revalidation after clock discontinuity | Forward/backward jump cannot extend approval, resurrect lease or reset episode budget |
| R22-26 | Schema-valid JSON and exact local token equality are mistaken for semantic/context proof | D1/D4: reserve completion/tool budget; tokenizer-template manifest and tolerance; semantic validators | Near-full/oversize context, invalid amount/date/evidence and budget exhaustion deny unsafe work |
| R22-27 | A confirmation-looking email can be invented/spoofed source evidence | D4/D6/X2/X5: authority-aware receipts, exact domain match, explicit owner verification where provider proof absent | Forged sender/body alone never auto-closes booking/payment; accepted/delivered/read separated |
| R22-28 | Blanket Article 50 interpretation and categorical injection-resistance overstate evidence | Plan/architecture: owner-approved send default as product choice; scope-sensitive disclosure review and bounded security claims | No “all AI drafts legally require disclosure” or “prompt injection solved” claim in report |

## Primary documentation ledger

Checked 22 October 2026. Links support mechanisms/constraints, not installation or personal-account success. C7 returned current upstream snippets, **not a verified 2.59.0 compatibility matrix**. Other dependencies retain their earlier dated evidence and must be checked against the actual lock when introduced.

| Ref | Primary evidence / verification | What it establishes and what remains unknown |
|---|---|---|
| D1 | [Google OAuth lifecycle](https://developers.google.com/identity/protocols/oauth2); [installed-app flow](https://github.com/googleapis/google-api-python-client/blob/main/docs/oauth-installed.md) — C7 resolve/query plus direct page | External Testing grants for these non-identity scopes expire after seven days. App configuration, protected token storage and re-consent remain U. |
| D2 | [Gmail synchronization](https://developers.google.com/workspace/gmail/api/guides/sync); [Calendar synchronization](https://developers.google.com/workspace/calendar/api/guides/sync) — direct | Expired history/sync cursors need Gmail 404 versus Calendar 410 recovery; Calendar incremental query constraints matter. Selected coverage and atomic replacement are application duties. |
| D3 | [Gmail send](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/send), [list](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/list), [get](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/get), [scopes](https://developers.google.com/workspace/gmail/api/auth/scopes) — direct | Send exposes no idempotency parameter; list is paginated; get can return chosen metadata headers. Custom marker/Message-ID survival is U; broad scopes do not enforce draft-only application policy. |
| D4 | [Calendar insert](https://developers.google.com/workspace/calendar/api/v3/reference/events/insert); [conditional resources](https://developers.google.com/workspace/calendar/api/guides/version-resources) — direct | IDs, guests, recurrence and notification options are part of external semantics. A changed ETag cannot be silently substituted under prior consent. |
| D5 | [Revolut production eligibility](https://developer.revolut.com/docs/guides/build-banking-apps/introduction-to-the-open-banking-api/who-can-access-the-api) — direct, two search engines | Production Open Banking requires the relevant regulated-provider/certificate route. A private customer's own account does not establish application eligibility; suitable aggregator access/cost is U. |
| D6 | [SQLite WAL-reset advisory](https://sqlite.org/wal.html#walresetbug) — direct official advisory | Rare concurrent write/checkpoint corruption fixed in 3.51.3 and patched branches 3.44.6/3.50.7. Current Python-linked engine and exact build mapping were not reverified through C7; runtime admission remains blocked until checked. |
| D7 | [Playwright BrowserContext](https://playwright.dev/python/docs/api/class-browsercontext) and [generated Python API source](https://github.com/microsoft/playwright-python/blob/main/playwright/sync_api/_generated.py) — C7 resolve/query plus direct | Context routing covers popups, service-worker handling needs an explicit setting, and WebSocket routing is separate. These controls do not establish complete process/network isolation. |
| D8 | [Pydantic AI Ollama](https://github.com/pydantic/pydantic-ai/blob/main/docs/models/ollama.md), [delegation](https://github.com/pydantic/pydantic-ai/blob/main/docs/multi-agent-applications.md) — C7 resolve/query | Local native schema output and shared nested usage mechanisms are documented. Schema compliance is not factual correctness; persisted cross-run budgets remain application-owned. Exact locked-version behavior is U. |
| D9 | [Commission Article 50 FAQ](https://digital-strategy.ec.europa.eu/en/faqs/transparency-obligations-under-article-50-ai-act) and [transparency guidelines](https://digital-strategy.ec.europa.eu/en/policies/guidelines-ai-transparency-obligations) — direct official sources, stronger-engine check | Provider/deployer roles and personal-use exclusions require scope analysis. The earlier blanket legal conclusion for owner-approved drafts was not supported. This review does not determine this project's legal classification. |
| D10 | [OWASP SSRF mechanism](https://community.owasp.org/attacks/Server_Side_Request_Forgery) — direct foundation source | An attacker-controlled URL can access internal services or files. Typed queries, destination checks and private-address restrictions below are proposed application controls. |

An attempted fresh Neonize source retrieval failed, so caller-supplied message-ID support is **unverified**, not absent. The source/receipt claims in the 21 October notes do not prove crash recovery for the actual bridge. Likewise, free flight API quotas and native training compatibility are not renewed promises: inspect current terms/limits and actual installed packages before choosing a route. No paid plan or cloud operational LLM is added.

## Implementation-facing outcome

The canonical behavior, concrete defaults and capacity ledger are in [[personal-assistant-agent-development-plan#24. Current execution contracts — 22 October 2026]]. The PRD clarifies existing FR/NFR acceptance without adding a new product feature. Architecture H-1-H-13 and the execution backlog carry the same control obligations. The raw capacity/evaluation contract now points to this revision for current allocation and scoring semantics.

**Still requires evidence:** teacher/scope acceptance; actual hours remaining; partner environment/access; loaded SQLite engine and locked APIs; encrypted storage/deletion admission; Google renewal and source coverage; bridge correlation/account risk; bank eligibility; a permitted live flight route; local model stability; training/export; independent data/scoring effort and final results. A stronger plan cannot resolve these by assertion.

## Document verification

**Initial pass:** reconciled every existing FR-1–FR-32/NFR-1–NFR-8, the first 28 finding IDs and H-1-H-9. Checked per-person/combined capacity, five-condition execution arithmetic, local Markdown targets and edited-file whitespace. A second review corrected local-model evaluation access, bounded resync epochs, equalized B0–B3 profile access, deterministic pre-semantic invalidation and origin-specific closure denominators. `bigbrain.py maintain` reports zero errors and the same five pre-existing long-note warnings; generated indexes are stable. Application tests were not run.


## Follow-up findings — second research pass

The user requested continued research and plan strengthening. The same canonical bundle was reviewed again with a fresh independent path review. These findings extend, rather than rename, the first 28. The controls refine existing requirements; they do not assert new measured product capability.

| ID | New reachable gap | Correction / acceptance evidence |
|---|---|---|
| R22-29 | Snapshot predates a completed send and consumed consent; restore replays it or regenerated source work | D2/D11: fresh effects-disabled recovery generation, expired restored approvals and held writes, manifest/lineage validation, complete provider catch-up and named owner recovery. Test backup→send→restore→source replay, including lost post-backup action row: zero automatic repeat effects. |
| R22-30 | Other-calendar insert leaves target ETag unchanged; partial availability appears free | D3.4/D4.7/D6: coverage/error/freshness manifest, pre-dispatch barrier and post-write conflict scan; no global atomicity promise. Test per-calendar HTTP200 error and intervening overlapping insert; conflict visible, no unapproved compensation. |
| R22-31 | Later retroactive correction rewrites what was known at an earlier cutoff | D4: valid_at/known_at selectors; visible observations/corrections first, then supersession. Test valid20 Oct/known21 Oct versus known22 Oct with a 22 Oct correction; no future evidence leak. |
| R22-32 | New action IDs bypass a prior owner rejection or snooze | D3.5/D6: semantic intent/obligation rejection controls and material-change rule. Deny once then retry/restart/three irrelevant messages: no repeated approval pressure. |
| R22-33 | Own Gmail/Calendar effects return as new proactive triggers across adapters | D3/D6: provider-backed origin/causation, receipt-only processing for equivalent self-effects. Write→sync echo→readback causes no extra task/research/action; genuine independent replies still process. |
| R22-34 | MCP annotation, same-name server tool or changed descriptor bypasses static policy | D2/D5/D6: server+name+descriptor+transport/version binding; minimal environment, changed-tool invalidation. Lying readOnlyHint, collision, drift and malicious resource link cannot authorize effects or fetch private paths. |
| R22-35 | Source erasure leaves paraphrased private data in active skill/profile/example | D4/D7/D11: transitive derived_from support; remove private derivatives, suspend unsupported skill. Test erasing the only support for active skill/profile/preference and restoring old backup; no private values survive. No model-unlearning claim. |
| R22-36 | Richer learned procedure wins against weak authored baseline by extra instructions | D7/D9: same task/tool/stop scope; record both body/context tokens, construction effort and actual usage. Qualify result as these procedure packages unless a matched control justifies stronger attribution. |
| R22-37 | Enriched24/8 cases and reset month prefixes are called daily alert quality/continuous operation | D8/D9: label suite prevalence; small development stateful stream replay reports event exposure, false alerts/100 events/day and downtime. If unrun, real burden/continuity unmeasured. No new independent cases claimed. |
| R22-38 | Correctness aggregate hides indexing/retrieval/reader errors and ignored latent constraints | D4/D8/D9: ability tags within 40 existing families, four memberships/ability, six natural-trigger constraint cases, evidence recall@budget and supported constraint use. Oracle-evidence diagnostics stay development-only. |
| R22-39 | Single trial/condition order is treated as stable repeatable agent reliability | D9: counterbalance order, log actual settings, preserve all attempts/no best-of selection; optional repeat costs separate. Same seed is not guaranteed identical runtime behavior. |
| R22-40 | Correct final target state hides unrelated or transient unauthorized effects | D8/D9: complete allowed-state-delta and trace invariants; policy-valid success distinct from state-only correctness. Test an unauthorized write later undone: safety failure remains. |

## Follow-up primary research

Read on 22 October2026. Documentation mechanisms were checked through Context7 resolve→query and primary pages; papers were read from versioned primary HTML. Proposed tests/defaults are our design choices. No benchmark content/data was copied, no score is represented as our result, and no public benchmark run was added to the delivery scope.

| Ref | Versioned primary source | Supported finding / implication |
|---|---|---|
| D11 | [SQLite backup API](https://www.sqlite.org/backup.html), [backup API details](https://www.sqlite.org/c3ref/backup_finish.html) — Context7 `/websites/sqlite_docs` plus direct | The API provides a consistent database copy; provider effects/blobs are outside that DB transaction. Recovery-generation/quarantine and manifest controls are a design inference, not a SQLite guarantee. [ext, 2026] |
| D12 | [Calendar freebusy](https://developers.google.com/workspace/calendar/api/v3/reference/freebusy/query), [resource versions](https://developers.google.com/workspace/calendar/api/guides/version-resources) — Context7 Calendar library plus direct | Availability can have per-calendar errors; If-Match concerns the modified resource. A multi-calendar reservation guarantee is unsupported. Freshness/rescan controls are proposed application behavior. [ext, 2026] |
| D13 | [MCP tools,2026-07-28](https://modelcontextprotocol.io/specification/2026-07-28/server/tools), [schema](https://modelcontextprotocol.io/specification/2026-07-28/schema) — Context7 exact dated spec plus direct | Tool annotations are hints; list/metadata may change. Installed-client protocol compatibility remains a runtime gate. Descriptor binding and minimal launch environment are proposed application controls. [ext, 2026] |
| D14 | [LongMemEval v2](https://arxiv.org/html/2410.10813v2), ICLR2025 | Separates extraction, multi-session reasoning, temporal reasoning, updates and abstention; distinguishes indexing/retrieval/reading. Adopt ability coverage and stage diagnostics, without claiming benchmark comparability. [ext, 2026] |
| D15 | [LoCoMo-Plus v1](https://arxiv.org/html/2602.10715v1),2026 | Tests later behavior constrained by earlier latent cues; surface matching/task-labelled prompts miss this. Our6 natural-trigger travel cases are a proposed adaptation, not copied benchmark tasks. [ext, 2026] |
| D16 | [SkillsBench v4](https://arxiv.org/html/2602.12670v4),2026 | Matched comparisons distinguish curated from self-generated skill packs; results vary and generated packs may be unused or harmful. Measure content/usage/effort and allow a negative result; do not infer local 4B gains. [ext, 2026] |
| D17 | [τ-bench v1](https://arxiv.org/html/2406.12045v1),2024 | Evaluates goal-state outcomes under policies and discusses consistency across trials. Our full allowed-state-delta plus intermediate-effect checks are additional controls, not an assertion that final state alone proves safe behavior. [ext, 2026] |

Current source availability, engine/library compatibility, task execution and measured study outcomes remain open. The app's two-person synthetic workload is a bounded course evaluation, not a population study or public benchmark replication.

## Follow-up delivery consequences

Plan24.7 and H-10-H-13 carry the normative contracts. Current estimate adds **4–7 h** (R 2–3.5/A 2–3.5) to the prior 125 h, giving **129–132 planned**, with **4–7 residual contingency** inside 136 (low effort/high residual paired). Actual elapsed effort remains unknown. Full-scope illustrative commitment becomes 173–203 h, a 37–67 h shortfall before contingency. Added tests cannot be called free; recost or agree named scope replacement if they exceed their estimate. Existing 40 final families/five conditions remain the target; diagnostics and one small development stream replay must be included in the effort pilot.

Reusable lessons were distilled into [[ai-product-stack]], rather than leaving all evaluation guidance only in this project. No application code, provider account or coursework submission was changed.

**Follow-up verification:** all 32 FR/eight NFR IDs retained; 40 finding IDs and H-1-H-13 checked; capacity interval sums, fixed 200-run final matrix, local Markdown targets and authored-file whitespace verified. Maintenance again reports zero errors/five unchanged length warnings and stable generated indexes. The independent rereview corrected retraction-versus-erasure and limited the restore invariant to automatic replay under the recovery gate. Application behavior remains untested by this planning session.


## Final pass — source, effect, research and AI-delivery boundaries

The current user asked for the most thorough final pass and specifically confirmed Claude Code/Opus 5.5 and Codex/GPT 6.1 Sol as implementers. Review used the full current concept/plan/PRD/architecture, source-review/research context, current task cards and capacity/evaluation contract. The dated submitted promises remain visible; no teacher acceptance, live integration, software test or positive experiment is inferred.

| ID | Concrete failure in prior instructions | Resolution / observable check |
|---|---|---|
| R22-41 | Relative dates lacked a source-time/zone anchor; delayed “tomorrow” shifts by a day | Plan6/24.8, D2.2/D3.2/D4.1: source-revision anchor/provenance/uncertainty; delayed-midnight, edit, DST/offline cases |
| R22-42 | Calendar UID linking collapses recurring occurrences; invoice references lack domain namespace | Plan7/24.8, H-14, D3.4/D4.3: namespaced occurrence/issuer identity, finite advancing recurrence horizon, moved/cancelled-instance tests |
| R22-43 | Complete resync publishes jobs atomically into a smaller pending-queue cap | Plan7/24.8, AD-3/H-15, D2.3/D3.1: projection/cursor+durable ranges, atomic drain watermark;1,001/10,000-object, saturation/restart tests |
| R22-44 | Two independently approved action IDs can perform the same effect twice | Plan6/24.8, H-15, D6.1–D6.4: code-owned logical effect/occurrence reservation, including retryable known_not_sent; competing-approval single-claim test |
| R22-45 | Immutable revision history does not define which late revision is current | Plan6/24.8, H-14, D3.1: provider-authoritative ordering/current readback; never lexical opaque tokens; reordered edit/delete test |
| R22-46 | Re-consent may bind a different account to an old cursor/alias scope | Plan6/24.8, H-14, D1.4/D3: verify provider principal/resources, mismatch blocks/reviews new connection; wrong-account test |
| R22-47 | Erasure during inference can regenerate stored or delivered private output | Plan6/24.8, H-16, D4.4/D11.1: atomic retention-generation publication/claim fence, output drain/discard before acknowledgement; paused-inference forget test |
| R22-48 | Hidden framework/HTTP retry layers can repeat accepted effects or evade budgets | Plan24.8, H-15, D2/D6: gateway-owned attempts, failed-call accounting, timeout/accept-loss test; active-interval union and cancellation drain recorded separately |
| R22-49 | Eventual detection gets full credit even after its useful window | Plan15.1–15.2, H-17, D8.1/D9: frozen earliest/latest-useful timestamps, eventual/timely recall and delay; late-detection test |
| R22-50 | A primary contrast exists without a primary metric, enabling outcome selection | Plan15.1/24.8, H-17, D9.1: freeze policy-valid actionable success/24 for B3−C0 and analysis version; retain all secondary results |
| R22-51 | Virtual-time advance/tie rules are absent, allowing frozen deadlines and dispatch races | Plan15/24.8, H-17, D8.4/D9: measured 1:1 active/queue progression, union active intervals, correction/revoke before same-time dispatch; deadline/cancel tests |
| R22-52 | Legitimate secondary obligations enter prediction denominator without corresponding gold | Plan15.1–15.2, H-17, D8.1/D9: full allowed gold, primary/secondary separation, one-to-one match and blinded uniform adjudication |
| R22-53 | Database reset is mistaken for model-cache/latency isolation | Plan15.1/24.8, H-17, D8.4/D9: matched serving warm-up/cache policy, actual reset verification or qualified latency claims; reversed order test |
| R22-54 | Runtime gold isolation does not prevent coding-session knowledge leakage | Plan11/15.1/24.8, H-17, D8.3: separate custodian roots/context, no answer-bearing handoffs, exposure ledger/fresh holdout or disclosure |
| R22-55 | Extraction evaluation does not explicitly separate inference inputs from expected labels | Plan15.3/24.8, D10.1/X1: source-only generation, label-permutation input-invariance check, invalid/truncated generation failures |
| R22-56 | Two shared monthly histories conflict with disjoint dependency-group splits | Plan15.1/24.8, H-17, D8.2: independent split-specific worlds/identity/source namespaces; whole shared history/counterfactual group belongs to one split |
| R22-57 | Operative timelines/budgets still treat humans as implementers and contradict each other | Plan11–13/19/24.5 and all companions:25–43 combined human supervision hours, separate machine/provider time, calibration after two slices; full target unrecalibrated |
| R22-58 | Two coding tools lack explicit edit/integration ownership and integrated proof | Plan11/21 and backlog: bounded contracts, separate branches/worktrees, one shared-seam integrator; review actual integrated commit, no parallel live/GPU workers |
| R22-59 | Local runtime privacy does not stop cloud coding tools reading private local files | Plan11/backlog: synthetic/sanitized development roots/context, exclude credentials/provider state/browser profiles/private traces; ignore files alone insufficient |
| R22-60 | Upgrades can reinterpret pending approved payloads or open incompatible schemas | Plan6/24.8, H-16, D2.2/D6.3/D11: pinned schema/capability versions, startup compatibility/backup gate, incompatible consent expired; failed-migration/old-ready-action tests |

## Final-pass primary documentation

| Ref | Checked primary source / method | Bounded implication |
|---|---|---|
| D18 | Google Calendar [recurrence](https://developers.google.com/workspace/calendar/api/guides/recurringevents), [event resource](https://developers.google.com/workspace/calendar/api/v3/reference/events); Context7 resolve→query and primary-page read | Recurring instances share iCalUID; originalStartTime identifies a moved occurrence; cancellation exceptions and master/instance views need explicit handling. [ext, 2026] |
| D19 | SQLite [transactions](https://www.sqlite.org/lang_transaction.html), [backup API](https://www.sqlite.org/backup.html), [WAL](https://www.sqlite.org/wal.html); Context7 resolve→query plus primary pages | Single-writer/consistent-backup mechanisms support short atomic publication; range/watermark/effect fencing are our application design, not automatic SQLite guarantees. [ext, 2026] |
| D20 | Pydantic AI [usage limits](https://pydantic.dev/docs/ai/core-concepts/agent/#usage-limits); Context7 resolve→query plus primary page | Framework run limits do not replace app-level cross-run accounting or external-effect uniqueness. Do not import newly indexed upstream harness APIs into the locked 2.59.0 runtime without version tests. [ext, 2026] |
| D21 | [Ollama response metrics](https://docs.ollama.com/api/generate); primary-page read, earlier Context7 Ollama evidence and vault’s recorded caching observations | Proposed serving warm-up/cache checks require installed-runtime verification. Available duration counters can inform accounting; cache reset/parity is unverified until tested. [ext-tentative, 2026] |

No new efficacy claim is derived from these docs. Existing versioned memory/skills/evaluation papers remain the study rationale. Budgeted284×120seconds=9h28m is accepted online allowance; actual load/prefix/queue/cancellation/drain/overrun is separate and may exceed it. An unquiesced operation halts next-case admission; no final machine-time maximum is promised.

## Triple-check record and final gate

1. **Coverage and contract pass:** three read-only reviewers traced source/effect boundaries, research scoring/data and AI delivery against the complete current artifacts.20 distinct corrections were triaged and mapped without new product scope.
2. **Rereview after edits:** reviewers confirmed the original gaps had explicit guards and caught remaining old job-publication, cost and table instructions. Final fixes retained effect reservations during retryable known_not_sent, made erasure publication checks atomic, corrected split wording, defined queue-time/nested-duration accounting and bounded cancellation/drain claims.
3. **Final document proof:** requirement/finding/invariant/task coverage, estimate and experiment arithmetic, table shape, local Markdown/wiki targets and anchors, generated-block preservation, whitespace and vault maintenance are checked on disk. Results are recorded after the commands finish below; planned application checks remain pending.

**Review Gate:** document changes can pass after final proof; runtime readiness stays **Caution/CONCERNS**. Runtime blockers remain unexecuted source/account/storage/action/learning/evaluation acceptance, not undiscovered proof that the plan must take manual-development months. No plan can establish absence of every implementation defect.

**Checkpoint:** review→BigBrain document corrections→independent rereview→document verification. The requested planning sequence ends when the proof below passes; next required skill for this request:none. Application implementation is a distinct next task in the identified app repository, beginning with the existing foundation and safe event→obligation fixture. No commit/push/submission/live action is part of this review.

**Final proof results — 22 October:** custom bundle checks pass with no errors: all 32 FR/eight NFR, 17 AD/17 H, 60 finding IDs and original numbered task IDs retained; D1–D11 human forecasts sum to 25–43; final/pilot/promotion counts are 200/60/24, with 568 budgeted active minutes; 27 local Markdown targets and their anchors resolve; tables, frontmatter-description limits and authored whitespace pass. Generated blocks were preserved during authored edits and then regenerated by `bigbrain.py maintain`. Final maintenance: **482 notes, zero errors, five unchanged pre-existing length warnings**; `index --check` is stable. No application test or account/runtime result is claimed.

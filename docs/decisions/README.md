# Decision records

One file per decision, named after the architecture decision it adds or amends (`AD-NN-*.md`).
Each record names the plan sections it implements and the code and tests that carry it. A later
plan change can then see which decision it overturns. Status is one of `proposed`, `adopted` or
`superseded by AD-NN`. The machine-checked map from plan to code is
[`docs/delivery/traceability.toml`](../delivery/traceability.toml).

| Decision | Status | Summary |
|---|---|---|
| [AD-25](AD-25-learned-workflows.md) | adopted by Rodrigo 26 Oct 2026, refined by AD-26; built in fixture mode (D5.6a–f); generalised by AD-35 | learned browser workflows stored as data and run by fixed code |
| [AD-26](AD-26-retrieval-and-workflow-memory.md) | adopted by Rodrigo 26 Oct 2026, in progress | one retrieval core for personal, observation, reference and workflow corpora; workflow memory, routes over clicks, quarantined extraction |
| [AD-27](AD-27-runtime-owner-channel-and-sources.md) | adopted by Rodrigo 26 Oct 2026, in progress | `pa run` supervisor, owner channel (CLI for tests, WhatsApp first, Telegram fallback), poison quarantine, retraction, Gmail 90-day window, backup and deletion manifest |
| [AD-28](AD-28-chat-tools-and-calendar-writes.md) | partly superseded by AD-30; sections 3-5 adopted (shipped in D4.15) | `calendar_create_event`, the live Google Calendar writer and the `calendar.events.owned` consent scope (adopted). Sections 1, 2 and 6 (closed tool list, slot call, typed `/approve` for every chat write, consent-gated skills) are replaced by AD-30: direct owner-chat writes, no consent gate, no closed slot list |
| [AD-29](AD-29-owner-added-mcp-servers.md) | adopted by Rodrigo 1 Nov 2026, amended by AD-30 on 2 Nov | MCP servers the owner adds from the shell: stdio only, every tool off by default and read-only, no effects in v1. Since AD-30 an enabled tool is a chat-agent tool behind a skill line, with one call per turn, an argument check, and fenced untrusted output that taints the turn (migration 033) |
| [AD-30](AD-30-john-ai-chat-agent.md) | adopted by Rodrigo 1 Nov 2026 | one tool-calling chat agent per owner turn, guided by templates; context pack with stated coverage; any language; the model corrects and forgets notes and writes chat skills, while owner-stated facts are saved only by the background owner-facts pass (8 Nov: chat saves removed); owner-chat calendar writes run directly; read-only web search; 8 Nov: a chat skill is stored only after a one-use owner tap (superseded by AD-33: skills are learned in the background, with an Undo) |
| [AD-31](AD-31-whatsapp-process-then-forget.md) | adopted by Rodrigo 2 Nov 2026 | every chat is read and processed; raw text is dropped after a grace period and only the derived memory, facts and tasks stay; retention is not erasure |
| [AD-32](AD-32-agent-templates-and-workflows.md) | adopted narrowed 2 Nov 2026 (Rodrigo: "only if necessary") | new model prompts (the AD-31 digest, the briefing) use the `*.agent.md` format; existing prompts stay put; no workflow runner and no librarian until measured |
| [AD-33](AD-33-john-learns-skills-and-workflows.md) | adopted by Rodrigo 8 Nov 2026 | John learns text-only chat skills in the background from what the owner asks for repeatedly (3 or more turns), tells the owner with an Undo button, and no longer writes skills in a chat turn (supersedes the AD-30 §14 ask-before-writing); workflows that act still need one owner tap, and drafting them alone is a later slice |
| [AD-34](AD-34-opt-in-hosted-inference.md) | adopted by Rodrigo 15 Nov 2026, in progress | the owner may run inference on the Claude API (`PA_MODEL_PROVIDER=anthropic`, key in the keyring, default `claude-haiku-5-5`) instead of the local model; local stays the default; no fallback in either direction; its own final-wire guard and the same input cap and episode budget; evaluation, probes and local-model tests refuse it |
| [AD-35](AD-35-learned-workflows-for-every-action.md) | adopted by Rodrigo (direction 18 Nov, design 30 Nov 2026, updated for AD-38, H1b, H5a and H6); built 30 Nov to 1 Dec 2026 (D7.6a to D7.6e and the wiring D7.6w) and released in v2.0.0 | a learned workflow for every new owner action, not only websites: code drafts typed steps over the tools John already has from the first clean, confirmed occurrence; a dry-run check before use; `reads` on with an Undo (proposed), `changes` with one tap; no new capability; compared with Hermes Agent in `docs/delivery/learned-workflows-research-2026-11-18.md` |
| [AD-36](AD-36-john-ai-app.md) | adopted by Rodrigo 24 Nov 2026, in progress | the John AI app for desktop and phone (Hyaline, React): served inside `john run` on loopback, on home Wi-Fi only after QR pairing, every action through the shared command router, approvals with the one-use code |
| [AD-37](AD-37-tasks-v2-and-visible-agents.md) | adopted by Rodrigo 24 Nov 2026, in progress | tasks v2: typed steps per obligation (kind templates, a tool-free planner role that names kinds only, the owner's own steps; migration 038), owner edits `/due`, `/rename`, `/wait`, `/resume`, `/remind`, `/step`, `/plan`, and the ceremonial orchestrator replaced by code routing; no new transition, no standing schedule, a step never closes an obligation |
| [AD-38](AD-38-one-harness-three-interfaces.md) | adopted by Rodrigo 25 Nov 2026, in progress (H1a-2, H1c and H2a merged) | one harness and three interfaces (terminal, Telegram, app): one owner-wide conversation with the interface derived from each turn's resource, one agent configuration, the reply goes where the question came from, one router grammar with a three-way parity test (H1c: commands run in the app through one runner), approvals across interfaces without reissue (an app confirmation code), the terminal joins the running `john run` and `beside_run` retires; what separates John from Hermes and the follow-through trail; slices H0 to H6 |
| [AD-39](AD-39-paired-phone-with-signed-writes.md) | adopted by Rodrigo 5 Dec 2026, built in APP-4 | the paired phone: QR pairing on the home network, a listener only while a phone is paired, every write signed by the device with a key derived from the QR fragment (never on the wire), one-use nonces, unsigned network writes refused; amends AD-38 N1 |
| [AD-40](AD-40-app-does-what-the-cli-does.md) | adopted by Rodrigo 6 Dec 2026, built in APP-7a to APP-7c | the app does what the CLI does: a control for every router command, desktop-only setup routes (sources, secrets write-only, onboarding, doctor, service, backup, update, export) refused to a signed phone, confirmations as in the CLI; uninstall, restore, recovery release, run and developer tools stay CLI-only |


## Slice ID note (2 November 2026)

The backlog (`docs/plan/implementation-backlog.md`) uses D11.4 for the approximately three-page report and D11.5 for the final demo, clean package and defence check. The repository reused both IDs for other work, so each ID meant two things. The repo's slices are renamed:

| Was (repo) | Now | File |
|---|---|---|
| D11.4 setup and tools (slices D11.4a to D11.4g) | **D11.7** (D11.7a to D11.7g) | `docs/slices/D11.7-setup-and-tools.md` |
| D11.5 one-command installer | **D11.6** | `docs/slices/D11.5-one-command-john.md` (file name kept; code comments, tests and commits that say "D11.5" for the installer are history) |

The backlog IDs **D11.4 (report) and D11.5 (final demo and defence) keep their backlog meaning.** AD-29 and AD-30 were written before the rename and still say "D11.4" for the setup design.

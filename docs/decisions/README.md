# Decision records

One file per decision, named after the architecture decision it adds or amends (`AD-NN-*.md`).
Each record names the plan sections it implements and the code and tests that carry it. A later
plan change can then see which decision it overturns. Status is one of `proposed`, `adopted` or
`superseded by AD-NN`. The machine-checked map from plan to code is
[`docs/delivery/traceability.toml`](../delivery/traceability.toml).

| Decision | Status | Summary |
|---|---|---|
| [AD-25](AD-25-learned-workflows.md) | adopted by Rodrigo 26 Oct 2026, refined by AD-26 | learned browser workflows stored as data and run by fixed code |
| [AD-26](AD-26-retrieval-and-workflow-memory.md) | adopted by Rodrigo 26 Oct 2026, in progress | one retrieval core for personal, observation, reference and workflow corpora; workflow memory, routes over clicks, quarantined extraction |
| [AD-27](AD-27-runtime-owner-channel-and-sources.md) | adopted by Rodrigo 26 Oct 2026, in progress | `pa run` supervisor, owner channel (CLI for tests, WhatsApp first, Telegram fallback), poison quarantine, retraction, Gmail 90-day window, backup and deletion manifest |
| [AD-28](AD-28-chat-tools-and-calendar-writes.md) | proposed (D4.15 draft) | chat tools: the model picks a tool from a closed list and code owns every value; `calendar_create_event`, the live Google Calendar writer, and the `calendar.events` consent scope |
| [AD-29](AD-29-owner-added-mcp-servers.md) | adopted by Rodrigo 1 Nov 2026 | MCP servers the owner adds from the shell: stdio only, every tool off by default and read-only, owner words only, untrusted fenced output, no effects in v1 |
| [AD-30](AD-30-john-ai-chat-agent.md) | adopted by Rodrigo 1 Nov 2026 | one tool-calling chat agent per owner turn, guided by templates; context pack with stated coverage; any language; the model edits memory, profile and chat skills; owner-chat calendar writes run directly; read-only web search |
| [AD-31](AD-31-whatsapp-process-then-forget.md) | adopted by Rodrigo 2 Nov 2026 | every chat is read and processed; raw text is dropped after a grace period and only the derived memory, facts and tasks stay; retention is not erasure |
| [AD-32](AD-32-agent-templates-and-workflows.md) | proposed 2 Nov 2026 (Rodrigo's idea, orchestrator defaults) | every model task gets an `*.agent.md` template and its job a `*.workflow.md`; code runs the steps, the model does one step at a time; a librarian agent curates the context database |

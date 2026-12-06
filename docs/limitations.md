# Limitations and feature ledger

What exists, at what level of evidence, as of 25 October 2026. `fixture_only` means synthetic
data, fake adapters and offline or scripted models; it is never a live or personal-data claim.
The authoritative, dated record is `docs/delivery/status.md`.

The table below is the 25 October ledger and is not rewritten for later versions; where it
differs, the current state in `docs/delivery/status.md` and the limitations in the release notes
win: [delivery/release-2.5.0.md](delivery/release-2.5.0.md) ("Known limits"), then
[release-v2.md](release-v2.md) ("Known limitations, new in this version"), then
[release-v1.1.md](archive/release-v1.1.md) and [release-v1.md](archive/release-v1.md).

| Capability (FR) | State | Evidence level | What is missing |
|---|---|---|---|
| Selected-source intake, dedupe, windows (FR-1, FR-9) | implemented | fixture_only; real-model triage on Rodrigo's GPU (23–25 Oct) | live WhatsApp/Gmail/Calendar adapters, provider cursors, reconnect |
| Temporal facts, identity, corrections (FR-11–FR-14) | implemented | fixture_only | personal admission, joint schema review |
| Obligations and closure predicates (FR-10, FR-19) | implemented | fixture_only | verifiers for booking, payment and submission receipts (only calendar readback closes) |
| Retrieval and context admission (FR-13) | lexical FTS + typed facts | fixture_only | measured embedding comparison and pre-pilot freeze |
| Scoped specialist + real MCP (FR-15) | implemented | fixture_only; one real-model episode (24 Oct) | live sites; MCP action server |
| Permission gateway, exact approvals (FR-16) | implemented (for Andrei's review) | fixture_only | real owner transport; nonce is stored inside the approval-request notice |
| Durable effects, unknown reconciliation (FR-17) | implemented (for Andrei's review) | fixture_only (fake owner channel, fake calendar) | real provider adapters and correlation (Calendar insert IDs, WhatsApp send IDs) |
| Reminders (FR-20) | delivery of due reminders | fixture_only | quiet hours, digest, catch-up after downtime, a scheduler process |
| Schedule repair (FR-21) | one flexible block | fixture_only | approved live Calendar write/readback |
| Bills (FR-22) | not implemented | — | invoice extraction, transaction matching, allocation |
| Personal skills (FR-23–FR-25, FR-27) | implemented | fixture_only, synthetic development validation | independent promotion cases (D8), real-model generator, planner wiring, owner-consented action-bearing activation |
| Fine-tuning route (FR-26) | dataset and scripts | not_run (every stage) | GPU training, export, local reload, held-out check (the eight checks are held out by name only: five of six families re-skin training templates) |
| Controlled experiment (FR-28) | harness, verifiers and metrics code | development cases only | hidden gold, promotion/pilot/final cases, frozen protocol, runs |
| Status/lineage, owner controls (FR-29, FR-30) | partial | fixture_only | `/status` `/tasks` `/why` `/correct` `/pause` execution |
| Recovery (FR-31) | start-up recovery of specialist claims and in-flight effects | fixture_only | recovery generation and restore fencing (H-10), backup/restore drill |
| Deletion (FR-32) | triggers across all derivative stores | fixture_only | backup/restore deletion manifest, personal admission |
| Leho, bank, documents/photos, flights (FR-5–FR-8) | browser fixtures for flights/Leho | fixture_only; live blocked | permitted live targets, egress isolation, bank eligibility, vision |
| Local inference only (NFR-1) | yes | measured probes 22–24 Oct | 30-minute representative workload |
| Personal-data controls (NFR-5) | fail-closed gate | refuses on the laptop (encryption not verified) | Device Encryption/BitLocker, ACL decision |

## Session-specific limits (25 October cloud session)

- No test ran in the cloud container (PyPI unreachable); every claim from that session rests on
  hosted CI runs on Windows and Ubuntu, recorded per slice.
- No GPU or Ollama: no `-m local_model` run on the new code.
- Andrei's packages (D3 parts, D6, D8, D9) were implemented for his review; they are not
  reviewed or signed off by him.
- No hidden gold exists in the repository; the four `sim/development/` cases are development
  cases visible to both partners by design.
- A mail from history about something still coming but with no date John AI can read is skipped
  when John first saw it, if it was already older than `PA_TRIAGE_UNDATED_MAX_AGE_DAYS` (14 days).
  A message about a date that is already over when John reads it never becomes a task, even a
  fresh one (an overdue bill included), and it does not update a task John already has; the
  owner can still ask for the task in the chat.
- A day and month with no year that fell within the last 90 days means that past day, so it
  makes no task: "Mum's birthday on 5 November" read on the 9th is skipped (after 90 days the
  same words mean next year's date), and an ambiguous "05/11" read after 5 November is taken as
  the 5th. In the chat, "remind me on 5 November" said on the 9th is refused as unclear rather
  than set for next year; name the year.

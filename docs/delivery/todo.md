# Open follow-ups (small, owned by whoever touches the area next)

## Resolve the owner entity from the setup record (D4.14c review)

`find_owner_entity` (`pa.ops.onboarding`) finds the owner's own entity by kind and display name
("Owner"). The supervisor's memory sync, `NextStepService` (through `ops/prepare.py`), `NlActions`
and the Telegram conversation services all use it, and each falls back to the placeholder
`no_owner_entity_yet` when `pa setup` has not run. Left as it is for now. TODO: have `pa setup`
record the entity ID it created (a row or a setting) and resolve it from that record, so no code
depends on a display name, and so the profile-subject check in `MemoryIndex` cannot be satisfied or
missed by a rename.

## One non-urgent notice per obligation per day (D6.8 review, deferred)

Plan section 9 asks for at most one non-urgent notice per obligation per day. The flagship probe
showed a new-task notice, an accept reply, a prepared notice and a reminder within about 35
minutes, and no code enforces the rule across templates (`prepared`, `new task`, reminders, the
digest). Out of scope for D6.8 (the noise rule is its own slice). TODO: one per-obligation,
per-local-day budget in the outbox/notification layer that every non-urgent template asks, with an
explicit exemption for approval requests and urgent reminders.

## The chat agent cannot show the stored options yet (D6.8 review finding 8, deferred)

The offers live in one prepared notice and in the stored `SpecialistPublication`; `/why` shows the
trigger events only, and `search` hides `pa_research:` events. After D4.17 merges: a read-only
`offers(task)` tool over the stored publication, `flight_search` in the chat agent's tools, and the
prepared result in the context pack's work section. Not touched by D6.8 (it is in
`channel/chat_tools.py`, which D4.17c removes).

## Triage slots need the owner's entity; round trips are not searched (D6.8)

A slot is attached to the alias-confirmed owner entity, else to the entity `pa setup` made, so an
installation that never ran `pa setup` keeps no destination. `rank_offers` returns nothing for a
return date, so a Christmas round trip is searched one way only. Both are named in the notice
("one-way") and in `docs/operations.md`.

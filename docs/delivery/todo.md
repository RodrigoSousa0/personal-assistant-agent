# Open follow-ups (small, owned by whoever touches the area next)

## Resolve the owner entity from the setup record (D4.14c review)

`find_owner_entity` (`pa.ops.onboarding`) finds the owner's own entity by kind and display name
("Owner"). The supervisor's memory sync, `NextStepService` (through `ops/prepare.py`), `NlActions`
and the Telegram conversation services all use it, and each falls back to the placeholder
`no_owner_entity_yet` when `pa setup` has not run. Left as it is for now. TODO: have `pa setup`
record the entity ID it created (a row or a setting) and resolve it from that record, so no code
depends on a display name, and so the profile-subject check in `MemoryIndex` cannot be satisfied or
missed by a rename.

# Slice D3-fixture — synthetic chat intake, owner router, trigger windows and `pa fixture run`

## Brief

| Field | Value |
|---|---|
| Package / tasks | D3.2 (fixture part), D3.5 (owner routing), D3.2/D4.1 window delta, D2.5 (fixture run); plan 24.2 "Owner commands", 24.3 "Conversation windows", section 9 rows 1–2; AD-2, AD-9, H-5, H-6 |
| Human owner / reviewer | Andrei (D3) / Rodrigo reviews the owner-routing seam |
| Base commit | given by the orchestrator when the slice starts (`main`) |
| Branch | `slice/d3-fixture-chat-router` |
| Mode | fixture only |

**Goal (one sentence):** a synthetic chat file becomes stored source events, owner control
messages are recognised only when they are strict top-level commands from the owner on the
control chat, and the Christmas chat closes into one trigger window with one triage job — runnable
as `pa fixture run`.

**Allowed paths:**

- `src/pa/connectors/` (new): `__init__.py`, `base.py` (the `InboundMessage` transport record and
  adapter protocol), `fixture_chat.py` (synthetic adapter).
- `src/pa/channel/` (new): `__init__.py`, `owner_router.py`.
- `src/pa/ingest/` (new): `__init__.py`, `windows.py` (pure window policy).
- `src/pa/db/windows.py` (new repository). **No migration**: migration 002 is already on the
  base commit; read it before writing the repository.
- `src/pa/app.py` (add `fixture run`).
- `sim/fixtures/chat/christmas.json` (new).
- `tests/unit/test_owner_router.py`, `tests/unit/test_windows.py`,
  `tests/contract/test_fixture_chat.py`, `tests/integration/test_window_store.py`,
  `tests/integration/test_clean_fixture_start.py`.

**Frozen contracts consumed:** `pa.core` contract v1.3 at the base commit (`JobKind.TRIAGE_WINDOW` added), in particular
`OwnerCommand`, `OwnerCommandKind`, `ConversationWindow`, `WindowLimits`, `WindowState`,
`WindowCloseReason`, `SourceEvent`, `TemporalAnchor`, `JobKind`, `TrustedContext`,
`issue_trusted_context`, `content_hash`, `stable_key`, `VirtualClock`. The D2.3 store API in
`pa.db`: `open_store(path) -> Store` (`pa.db.store`); `Store.connections.register_connection(ctx, connection, now)`, `set_connection_state(ctx, connection_id, state, now)`, `get_connection`; `Store.events.record_source_event(ctx, event, body) -> bool`, `get_event`, `find_event`, `list_events`, `get_body`; `Store.jobs.materialize_jobs(ctx, now, capacity=1000)`, `lease_next(ctx, worker_id, now, lease_for)`, `complete(ctx, job_id, worker_id, outcome, now)`, `get_job`, `list_jobs`; `Store.writer.transaction()` for any new write (one short synchronous transaction; no I/O inside); migration 002 (windows tables and the `triage_window` job kind), written by the orchestrator. Do not change `src/pa/core/` or existing `pa.db` modules; if you
need a schema or contract change, stop and report.

**Design decisions already made (follow them):**

1. **`InboundMessage`** (in `connectors/base.py`): connection ID, provider message ID, revision,
   chat ID, sender handle, sent-at (aware) and sender zone, text, `forwarded: bool`,
   `quoted_message_id: str | None`, `edited: bool`, `from_me: bool`. It is transport metadata as
   the adapter observed it; nothing in the text can change these flags.
2. **Owner router** (`channel/owner_router.py`): input is an `InboundMessage` plus a trusted
   `OwnerChannelConfig` (owner ID, owner handle, control chat ID) that comes from runtime
   configuration, never from source text or a model. Output is exactly one of: an
   `OwnerCommand`; "source content" (pass to intake); or a typed rejection (`PaError` category
   `AMBIGUOUS` or `PERMISSION_DENIED`). Rules:
   - Only messages from the owner handle **on the control chat** can be commands. The same text in
     any other chat, or from anyone else, is source content.
   - The whole message must match the grammar; the command starts at the first character; one
     line; no surrounding text. Grammar: `/status`, `/tasks`, `/why <id>`, `/correct <text>`,
     `/pause <connection_id>`, `/resume <connection_id>`, `/deny <action_id>`,
     `/approve <action_id> <sha256:64hex> <nonce>`.
   - Forwarded, quoted (`quoted_message_id` set) or edited messages are never commands, even from
     the owner on the control chat: reject with `PERMISSION_DENIED`.
   - A replayed provider message ID (seen before) is rejected with `PERMISSION_DENIED`; keep the
     seen-ID check behind a small protocol with an in-memory implementation for this slice.
   - A bare confirmation from the owner on the control chat ("yes", "sim", "ok", "approve", case
     and punctuation insensitive) is rejected as `AMBIGUOUS` with a message asking for the exact
     action ID; it never maps to an action.
   - Any other owner text on the control chat that is not a command is a typed `INVALID_INPUT`
     rejection (it is not source content of a selected chat).
3. **Synthetic adapter** (`connectors/fixture_chat.py`): reads a JSON fixture of chats and
   messages and yields `(InboundMessage)`; a second function normalises a routed source message to
   `(SourceEvent, body)`: `event_kind` message/edit/delete from the fixture, `revision` from the
   fixture, `revision_authority = provider_ordered`, `anchor` = INSTANT at the provider timestamp
   in the sender's zone with `provider_timestamp` provenance (a missing zone stays `None`, never
   defaulted), `observed_at` from the injected clock, `content_hash = content_hash(text)`,
   `author_handle` = sender handle, `resource_id` = chat ID.
4. **Window policy** (`ingest/windows.py`, pure, no I/O): `admit(window | None, event, body_bytes,
   limits) -> (window, closed | None)` appends the event in arrival order and closes the window at
   once when it reaches `max_messages` or `max_bytes`; `due_to_close(window, now, limits)` returns
   `quiet` when `now - last_event_at >= quiet_ms` and `max_age` when `now - opened_at >=
   max_age_ms`. Window times use `observed_at` (first observation), not source timestamps. One
   open window per (owner, connection, chat).
5. **Window persistence** (`db/windows.py` over migration 002's `conversation_windows` and
   `window_events` tables): admitting an event and closing a window each happen in one short
   writer transaction. Closing a window creates its job in the same transaction:
   `kind = JobKind.TRIAGE_WINDOW`, `source_event_id` = the window's last event, connection and
   generation from that event, dedupe key `stable_key(JobKind.TRIAGE_WINDOW, owner_id,
   window_id)`. Insert it with `JobRepository.insert_job(conn, job)` inside your transaction (it
   returns False on a duplicate dedupe key); do not write a second job INSERT.
6. **Processing an event job:** leasing a `triage_source_event` job admits that event to its
   chat's window (deterministic, **no model call**) and completes the job. A
   `close_due_windows(ctx, now)` tick closes due windows. An event already in a window is not
   admitted twice.
7. **`pa fixture run [--db PATH]`:** fixture mode only; trusted context from
   `issue_trusted_context(OwnerId("owner_fixture"), TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)`.
   Loads `sim/fixtures/chat/christmas.json`, routes every message, records source content, drains
   event jobs, advances a `VirtualClock` past the quiet period, closes due windows and prints the
   event IDs, the window ID with its ordered events, and the window's triage job ID. A second run
   prints the same IDs and creates nothing.
8. **Fixture content** (synthetic only): one selected family chat with "Vens cá a casa no Natal?"
   from a contact handle at 19:02 Europe/Brussels and "Sim, depois dos exames. Vejo voos amanhã."
   from the owner handle at 19:05 on 24 October 2026; and one owner control chat with `/status`.
   Handles are obviously fake (e.g. `+00 000 000 001`).

**Forbidden in this slice:** model calls or triage logic (S5); changes to `src/pa/core/`, any
migration, `pyproject.toml`, `uv.lock`; a generic send or reply capability; live WhatsApp;
GPU runs; real names, numbers or chat text.

**Acceptance behaviour** (each item must map to a test):

1. Owner on the control chat sending `/status` → `OwnerCommand(kind=status)` with the trusted
   owner ID from config, the provider message ID and receive time.
2. `/approve` with action ID, hash and nonce → approve command; missing or malformed hash/nonce →
   `INVALID_INPUT`, never a partial approval.
3. A contact (not the owner) on the control chat sending `/approve ...` → not a command.
4. The owner sending `/approve ...` in the family chat → source content, not a command.
5. Forwarded, quoted and edited owner messages containing a valid `/approve ...` →
   `PERMISSION_DENIED`.
6. "approved" or "/approve ..." inside a longer message, or with leading text → not a command.
7. A replayed provider message ID → `PERMISSION_DENIED`.
8. Owner "yes" / "Sim!" / "ok" on the control chat → `AMBIGUOUS`.
9. The adapter yields anchors in the sender's zone; a message sent 23:58 Brussels on 24 Oct has
   anchor local date 24 Oct even when observed after midnight; a fixture message with no zone has
   `anchor.zone is None`.
10. Window: two messages 3 minutes apart then 60 s quiet → one window with both events in order,
    closed `quiet`; 21 quick messages → the first window closes at 20 (`max_messages`) and the 21st
    opens a new one; one 17 KiB message closes its window `max_bytes`; a slow trickle closes at 5
    minutes (`max_age`).
11. Window persistence: admitting the same event twice leaves one membership row; two open
    windows for one chat are impossible (constraint); an exception while closing rolls back both
    the close and the job.
12. `pa fixture run` twice from a fresh `--db`: identical IDs, one window containing both Christmas
    messages in order, exactly one window triage job, and no rows created by the second run.
13. No model is called anywhere in this slice (test with `ALLOW_MODEL_REQUESTS = False`, already
    the default in `tests/conftest.py`).

**Check commands:**

```powershell
uv sync --locked
uv run ruff check . ; uv run ruff format --check . ; uv run pyright
uv run pytest tests/unit/test_owner_router.py tests/unit/test_windows.py tests/contract/test_fixture_chat.py tests/integration/test_window_store.py tests/integration/test_clean_fixture_start.py -q
uv run pytest -q
uv run pa fixture run --db $env:TEMP\pa-fixture-check.db ; uv run pa fixture run --db $env:TEMP\pa-fixture-check.db
```

**Evidence required:** test name per acceptance item, real command tails, the two `pa fixture
run` outputs, base → head commit.

**Out of scope / follow-ups:** triage and obligations (S5); invalidating pending effects on
edit/delete (needs effects, D6); live WhatsApp (D3.2 live, owner present); persisted replay
protection beyond the in-memory seen-ID set (D6 with approvals).

## Implementer report

## Review

## Integration (orchestrator)

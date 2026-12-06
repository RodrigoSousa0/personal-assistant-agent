"""The rich synthetic world of the forget preview (H5a part B1), and an oracle that does not use the
dry run's SQL.

Two owners: OWNER has a control connection (owner chat turns from Telegram, the terminal and the
app), a WhatsApp connection with two chats, and a row in nearly every store an erasure reaches
(see the acceptance list in `docs/slices/H5a-explain-and-forget.md`); OTHER has the same content
hashes, chat IDs, note text, page IDs and reply references, so a selection or sweep without the
owner bound shows as a changed row of OTHER.

`snapshot` reads every owner-scoped table before and after an erasure, and `oracle_counts` turns the
difference into a count per `ErasureStore` through the fixed map in `STORE_OF_TABLE`. Every
fixture is synthetic.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from pa.core.canonical import content_hash
from pa.core.ids import OwnerId
from pa.core.models import RuntimeMode, TrustedChannel, TrustedContext, issue_trusted_context
from pa.db.erasure_reach import RESEARCH_PROVIDER_PREFIX, ErasureStore
from pa.db.staged_research import research_event_ids
from pa.db.store import Store, open_store
from pa.ops.deletion_manifest import DeletionManifest

STAMP = "2026-11-26T09:00:00.000000Z"
LATER = "2026-11-27T09:00:00.000000Z"
HASH = "sha256:" + "d" * 64
ANCHOR = (
    '{"precision":"unknown","provenance":"provider_timestamp","at":null,"day":null,"zone":null}'
)

OWNER = "owner_fw_a"
OTHER = "owner_fw_b"
CTRL = "conn_fw_ctrl"
WA = "conn_fw_wa"
OTHER_CTRL = "conn_fw_ctrl_b"
OTHER_WA = "conn_fw_wa_b"
CTRL_CHAT = "5000"  # the paired Telegram chat
CLI_CHAT = "john-cli"
APP_CHAT = "john-app"
CHAT_A = "chat_fw_a"
CHAT_B = "chat_fw_b"
HOST = "docs.example.test"

SENTINEL = "SENTINEL-"  # every text the world stores starts with this
SENTINELS = (
    "SENTINEL-body",
    "SENTINEL-note",
    "SENTINEL-digest",
    "SENTINEL-task",
    "SENTINEL-reply",
    "SENTINEL-handle",
    "SENTINEL-chatid",
    "SENTINEL-notice",
    "SENTINEL-profile",
)

SHARED_TEXT = "SENTINEL-body shared by two chats"


def owner_ctx(owner: str = OWNER) -> TrustedContext:
    return issue_trusted_context(OwnerId(owner), TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)


@dataclass(slots=True)
class World:
    store: Store
    ctx: TrustedContext
    other_ctx: TrustedContext
    path: Path


def _bodies(conn: sqlite3.Connection, owner: str, text: str) -> str:
    h = content_hash(text)
    conn.execute(
        "INSERT OR IGNORE INTO source_bodies (owner_id, content_hash, body) VALUES (?, ?, ?)",
        (owner, h, text),
    )
    return h


def event(
    conn: sqlite3.Connection,
    owner: str,
    event_id: str,
    connection: str,
    provider: str,
    resource: str,
    text: str | None = None,
    *,
    revision: str = "1",
    retention: str = "retained",
) -> None:
    h = _bodies(conn, owner, text if text is not None else f"SENTINEL-body of {event_id}")
    conn.execute(
        "INSERT INTO source_events (event_id, owner_id, connection_id, connection_generation,"
        " provider_id, revision, revision_authority, event_kind, provider_principal, resource_id,"
        " anchor_json, observed_at, content_hash, retention) VALUES (?, ?, ?, 1, ?, ?,"
        " 'provider_ordered', 'message', 'principal', ?, ?, ?, ?, ?)",
        (event_id, owner, connection, provider, revision, resource, ANCHOR, STAMP, h, retention),
    )


def reference(event_id: str, provider: str) -> dict[str, object]:
    return {
        "source_event_id": event_id,
        "provider_id": provider,
        "revision": "1",
        "span_start": 0,
        "span_end": 5,
        "observed_at": STAMP,
        "url": None,
    }


def chunk(
    conn: sqlite3.Connection,
    owner: str,
    chunk_id: str,
    corpus: str,
    source_ref: str,
    *,
    event_id: str | None = None,
    connection: str | None = None,
) -> None:
    text = f"SENTINEL-chunk {chunk_id}"
    conn.execute(
        "INSERT INTO retrieval_chunks (chunk_id, owner_id, corpus, source_kind, source_ref,"
        " event_id, connection_id, connection_generation, ordinal, span_start, span_end, header,"
        " text, content_hash, lexical_length, chunker_version, created_at) VALUES (?, ?, ?, 'k',"
        " ?, ?, ?, ?, 0, 0, ?, 'h', ?, ?, 1, 1, ?)",
        (
            chunk_id,
            owner,
            corpus,
            source_ref,
            event_id,
            connection,
            1 if event_id else None,
            len(text),
            text,
            content_hash(text),
            STAMP,
        ),
    )


def vectors(conn: sqlite3.Connection, owner: str, chunk_id: str, generations: list[int]) -> None:
    digest = conn.execute(
        "SELECT content_hash FROM retrieval_chunks WHERE chunk_id = ?", (chunk_id,)
    ).fetchone()[0]
    for generation in generations:
        conn.execute(
            "INSERT INTO chunk_vectors (generation_id, chunk_id, owner_id, content_hash, vector)"
            " VALUES (?, ?, ?, ?, ?)",
            (generation, chunk_id, owner, digest, bytes(16)),
        )


def note(
    conn: sqlite3.Connection,
    owner: str,
    note_id: str,
    kind: str,
    source: str,
    sources: tuple[str, ...] = (),
    *,
    history: int = 1,
) -> None:
    conn.execute(
        "INSERT INTO owner_notes (owner_id, note_id, kind, key, text, source, turn_id, created_at,"
        " updated_at, last_used_at) VALUES (?, ?, ?, ?, 'SENTINEL-note text', ?, 'turn_fw', ?, ?,"
        " ?)",
        (
            owner,
            note_id,
            kind,
            None if kind != "profile" else f"k_{note_id}",
            source,
            STAMP,
            STAMP,
            STAMP,
        ),
    )
    for ref in sources:
        conn.execute(
            "INSERT INTO owner_note_derivations VALUES (?, ?, ?)", (owner, note_id, f"event:{ref}")
        )
    for _ in range(history):
        conn.execute(
            "INSERT INTO owner_note_history (owner_id, note_id, op, kind, before_text, after_text,"
            " at, turn_id) VALUES (?, ?, 'update', ?, 'SENTINEL-note before',"
            " 'SENTINEL-note after', ?, 'turn_fw')",
            (owner, note_id, kind, STAMP),
        )


def build_world(path: Path, *, manifest: DeletionManifest | None = None) -> World:
    store = open_store(path, deletion_manifest=manifest)
    world = World(store, owner_ctx(), owner_ctx(OTHER), path)
    with store.writer.transaction() as c:
        _seed(c)
    return world


def _seed(c: sqlite3.Connection) -> None:
    for owner in (OWNER, OTHER):
        c.execute("INSERT INTO owners VALUES (?, ?)", (owner, STAMP))
        c.execute("INSERT INTO skill_catalog_heads VALUES (?, 1, ?)", (owner, STAMP))
    for conn_id, owner in (
        (CTRL, OWNER),
        (WA, OWNER),
        (OTHER_CTRL, OTHER),
        (OTHER_WA, OTHER),
    ):
        c.execute(
            "INSERT INTO connections VALUES (?, ?, 'fixture', 'principal', 'active', 1, ?, ?)",
            (conn_id, owner, STAMP, STAMP),
        )
    # AD-42: a watched site's settings, so the oracle proves no erasure scope touches them.
    for owner, digit in ((OWNER, "a"), (OTHER, "b")):
        site_conn = f"conn_fw_site_{digit}"
        c.execute(
            "INSERT INTO connections VALUES (?, ?, 'fixture', 'principal', 'active', 1, ?, ?)",
            (site_conn, owner, STAMP, STAMP),
        )
        c.execute(
            "INSERT INTO browser_sites (owner_id, site_id, name, host, family, workflow_id,"
            " connection_id, sign_in_paths_json, created_at)"
            " VALUES (?, ?, 'Leho', 'leho.example.test', 'course_deadlines', 'wf_leho', ?,"
            " '[]', ?)",
            (owner, "site_" + digit * 16, site_conn, STAMP),
        )
    for owner in (OWNER, OTHER):
        c.execute(
            "INSERT INTO vector_generations (owner_id, model, model_digest, dimension,"
            " prefix_scheme, chunker_version, state, created_at, completed_at)"
            " VALUES (?, 'm1', 'd1', 4, 'p', 1, 'complete', ?, ?)",
            (owner, STAMP, STAMP),
        )
        c.execute(
            "INSERT INTO vector_generations (owner_id, model, model_digest, dimension,"
            " prefix_scheme, chunker_version, state, created_at, completed_at)"
            " VALUES (?, 'm2', 'd2', 4, 'p', 1, 'complete', ?, ?)",
            (owner, STAMP, STAMP),
        )
        c.execute(
            "INSERT INTO conversation_sessions (owner_id, session_id, started_at)"
            " VALUES (?, 'ses_fw', ?)",
            (owner, STAMP),
        )
    gens = {
        owner: [
            r[0]
            for r in c.execute(
                "SELECT generation_id FROM vector_generations WHERE owner_id = ? ORDER BY 1",
                (owner,),
            )
        ]
        for owner in (OWNER, OTHER)
    }

    for owner, ctrl, wa in ((OWNER, CTRL, WA), (OTHER, OTHER_CTRL, OTHER_WA)):
        sfx = "" if owner == OWNER else "_b"
        # owner chat messages from the three interfaces; each has a turn and a reply
        chat_events = (
            (f"evt_tg1{sfx}", CTRL_CHAT, "SENTINEL-body same text in two messages"),
            (f"evt_tg2{sfx}", CTRL_CHAT, None),
            (f"evt_cli1{sfx}", CLI_CHAT, None),
            (f"evt_app1{sfx}", APP_CHAT, None),
        )
        for eid, resource, text in chat_events:
            event(c, owner, eid, ctrl, f"owner_command:chat:{eid}", resource, text)
        # the owner's own task command and the task it created (survives `/forget chat`)
        event(c, owner, f"evt_task_cmd{sfx}", ctrl, f"owner_command:task:{sfx or 'a'}1", CTRL_CHAT)
        event(c, owner, f"evt_task_cmd2{sfx}", ctrl, f"owner_command:task:{sfx or 'a'}2", CTRL_CHAT)
        # WhatsApp chats A and B
        event(c, owner, f"evt_a1{sfx}", wa, f"wa:a1{sfx}", CHAT_A)
        event(c, owner, f"evt_a2{sfx}", wa, f"wa:a2{sfx}", CHAT_A)
        event(c, owner, f"evt_a3{sfx}", wa, f"wa:a3{sfx}", CHAT_A, SHARED_TEXT)
        event(c, owner, f"evt_b1{sfx}", wa, f"wa:b1{sfx}", CHAT_B, SHARED_TEXT)
        event(c, owner, f"evt_b2{sfx}", wa, f"wa:b2{sfx}", CHAT_B)
        event(c, owner, f"evt_a1_rev2{sfx}", wa, f"wa:a1{sfx}", CHAT_A, revision="2")
        # staged research for the chat A task
        research = f"obl_a{sfx}"
        _, search_id, read_id = research_event_ids(owner, research, 1)
        for rid in (search_id, read_id):
            event(c, owner, rid, wa, f"{RESEARCH_PROVIDER_PREFIX}{rid}", CHAT_A)

        # obligations
        due = json.dumps({"end": LATER, "zone": "Europe/Brussels", "label": "Friday"})
        obligations = (
            (f"obl_ctrl{sfx}", ctrl, CTRL_CHAT, f"evt_tg1{sfx}", "source"),
            (f"obl_task1{sfx}", ctrl, CTRL_CHAT, f"evt_task_cmd{sfx}", "owner"),
            (f"obl_task2{sfx}", ctrl, CTRL_CHAT, f"evt_task_cmd2{sfx}", "owner"),
            (f"obl_a{sfx}", wa, CHAT_A, f"evt_a1{sfx}", "source"),
            (f"obl_b{sfx}", wa, CHAT_B, f"evt_b1{sfx}", "source"),
            (f"obl_cite{sfx}", wa, CHAT_B, f"evt_a2{sfx}", "source"),
        )
        for n, (oid, conn_id, chat, cited, origin) in enumerate(obligations, start=1):
            provider = (
                "owner_command:task:x" if origin == "owner" else "tg:x" if "tg" in cited else "wa:x"
            )
            c.execute(
                "INSERT INTO obligations (obligation_id, owner_id, creation_key, connection_id,"
                " resource_id, kind, title, state, tentative, due_json, evidence_json, revision,"
                " next_action, closure, receipt_id, created_at, updated_at, origin)"
                " VALUES (?, ?, ?, ?, ?, 'other', 'SENTINEL-task title', 'active', 0, ?, ?, 1,"
                " 'SENTINEL-task next', 'owner_verified', NULL, ?, ?, ?)",
                (
                    oid,
                    owner,
                    f"sha256:{n:032x}{ord(owner[-1]):032x}",
                    conn_id,
                    chat,
                    due,
                    json.dumps([reference(cited, provider)]),
                    STAMP,
                    STAMP,
                    origin,
                ),
            )
        c.execute(
            "INSERT INTO obligation_steps (step_id, owner_id, obligation_id, ordinal, kind, label,"
            " state, origin, obligation_revision, revision, created_at, updated_at) VALUES"
            " (?, ?, ?, 1, 'custom', 'SENTINEL-task step', 'todo', 'owner', 1, 1, ?, ?)",
            (f"step_a{sfx}", owner, f"obl_a{sfx}", STAMP, STAMP),
        )
        c.execute(
            "INSERT INTO obligation_steps (step_id, owner_id, obligation_id, ordinal, kind, label,"
            " state, origin, obligation_revision, revision, created_at, updated_at) VALUES"
            " (?, ?, ?, 1, 'custom', 'SENTINEL-task step', 'todo', 'owner', 1, 1, ?, ?)",
            (f"step_ctrl{sfx}", owner, f"obl_ctrl{sfx}", STAMP, STAMP),
        )
        # cached run output of a window of chat A and one of the control chat
        c.execute(
            "INSERT INTO episodes VALUES (?, ?, 8, 120000, 2, 0, 0, 0, 0, ?, ?)",
            (f"ep_fw{sfx}", owner, STAMP, STAMP),
        )
        for window, conn_id, chat in (
            (f"win_a{sfx}", wa, CHAT_A),
            (f"win_ctrl{sfx}", ctrl, CTRL_CHAT),
        ):
            c.execute(
                "INSERT INTO conversation_windows (window_id, owner_id, connection_id,"
                " resource_id, state, opened_at, last_event_at, total_bytes, closed_at,"
                " close_reason) VALUES (?, ?, ?, ?, 'closed', ?, ?, 0, ?, 'quiet')",
                (window, owner, conn_id, chat, STAMP, STAMP, STAMP),
            )
            c.execute(
                "INSERT INTO runs (run_id, owner_id, episode_id, window_id, status, model_id,"
                " prompt_version, model_calls, started_at, ended_at, output_json) VALUES (?, ?,"
                " ?, ?, 'completed', 'm', 'v1', 0, ?, ?, '{\"x\": 1}')",
                (f"run_{window}", owner, f"ep_fw{sfx}", window, STAMP, STAMP),
            )

        # facts, an alias, memory entries
        c.execute(
            "INSERT INTO entities (owner_id, entity_id, display_name, created_at)"
            " VALUES (?, 'ent_fw', 'Synthetic', ?)",
            (owner, STAMP),
        )
        c.execute("INSERT INTO fact_slots VALUES (?, 'ent_fw', 'likes', 3, ?)", (owner, STAMP))
        for revision, fact in enumerate(
            (f"fact_a{sfx}", f"fact_ctrl{sfx}", f"fact_free{sfx}"), start=1
        ):
            c.execute(
                "INSERT INTO fact_changes (fact_id, owner_id, subject_id, predicate, revision,"
                " mutation_key, payload_hash, operation, observed_at, recorded_at, payload_json,"
                " erased) VALUES (?, ?, 'ent_fw', 'likes', ?, ?, ?, 'assert', ?, ?, '{\"v\": 1}',"
                " 0)",
                (fact, owner, revision, f"m_{fact}", HASH, STAMP, STAMP),
            )
        c.execute(
            "INSERT INTO fact_supports VALUES (?, ?, ?)", (owner, f"fact_a{sfx}", f"evt_a1{sfx}")
        )
        c.execute(
            "INSERT INTO fact_supports VALUES (?, ?, ?)",
            (owner, f"fact_ctrl{sfx}", f"evt_tg1{sfx}"),
        )
        c.execute(
            "INSERT INTO identity_aliases VALUES (?, ?, 'SENTINEL-handle', 'ent_fw', '[]', ?)",
            (owner, wa, STAMP),
        )
        c.execute(
            "INSERT INTO alias_sources VALUES (?, ?, 'SENTINEL-handle', ?)",
            (owner, wa, f"evt_a1{sfx}"),
        )

        # chunks: personal (with two vector generations), observation, workflow, reference, memory
        for cid, eid in (
            (f"chk_a1{sfx}", f"evt_a1{sfx}"),
            (f"chk_a2{sfx}", f"evt_a2{sfx}"),
            (f"chk_b1{sfx}", f"evt_b1{sfx}"),
        ):
            chunk(c, owner, cid, "personal", f"wa:{cid}", event_id=eid, connection=wa)
            vectors(c, owner, cid, gens[owner])
        chunk(c, owner, f"chk_obs{sfx}", "observation", f"obs:{owner}")
        vectors(c, owner, f"chk_obs{sfx}", gens[owner][:1])
        chunk(c, owner, f"chk_wf{sfx}", "workflow", f"wf:{owner}")
        chunk(c, owner, f"chk_ref{sfx}", "reference", f"{HOST}/start")
        chunk(c, owner, f"chk_mem_fact{sfx}", "memory", f"fact:fact_a{sfx}")
        chunk(c, owner, f"chk_mem_obl{sfx}", "memory", f"obligation:obl_a{sfx}")
        c.execute(
            "INSERT INTO web_sites (owner_id, host, scheme, start_path, prefixes_json,"
            " refresh_hours, added_at) VALUES (?, ?, 'https', '/start', '[\"/\"]', 24, ?)",
            (owner, HOST, STAMP),
        )
        c.execute(
            "INSERT INTO web_site_pages VALUES (?, ?, ?, ?, ?, ?)",
            (owner, HOST, f"{HOST}/start", HASH, STAMP, STAMP),
        )
        # step snapshots (owner-wide)
        c.execute(
            "INSERT INTO workflows (owner_id, workflow_id, version, role, task_family, site_key,"
            " state, definition_json, payload_hash, created_at) VALUES (?, 'flow_fw', 1,"
            " 'workflow', 'f', 's', 'candidate', '{}', ?, ?)",
            (owner, "sha256:" + "e" * 64, STAMP),
        )
        c.execute(
            "INSERT INTO workflow_runs VALUES (?, 'wrun_fw', 'flow_fw', 1, ?, ?, 'completed',"
            " NULL, 0, 0, 0, 0, 0, 0, '[]')",
            (owner, STAMP, STAMP),
        )
        c.execute(
            "INSERT INTO workflow_step_snapshots VALUES (?, 'wrun_fw', 0, 'flow_fw', 1, 'match',"
            " 'SENTINEL-region', ?)",
            (owner, STAMP),
        )

        # quarantine rows, a staged copy and a calendar slot of chat A's first message
        for provider, revision, h in ((f"wa:a1{sfx}", "1", HASH), (f"wa:a1{sfx}", "9", None)):
            c.execute(
                "INSERT INTO sync_quarantine VALUES (?, ?, 1, 'b_q', ?, ?, ?, 'invalid_item', 'e',"
                " ?, ?, ?, 1, NULL)",
                (owner, wa, "sha256:" + "a" * 64, provider, revision, h, STAMP, STAMP),
            )
        c.execute(
            "INSERT INTO sync_batches (batch_id, owner_id, connection_id, connection_generation,"
            " query_fingerprint, mode, base_version, state, created_at, updated_at)"
            " VALUES (?, ?, ?, 1, ?, 'incremental', 0, 'abandoned', ?, ?)",
            (f"batch_fw{sfx}", owner, wa, "sha256:" + "b" * 64, STAMP, STAMP),
        )
        for ordinal, provider in ((0, f"wa:a1{sfx}"), (1, f"wa:b2{sfx}")):
            c.execute(
                "INSERT INTO sync_staged_events VALUES (?, ?, ?, ?, ?, ?)",
                (
                    owner,
                    f"batch_fw{sfx}",
                    ordinal,
                    HASH,
                    json.dumps({"connection_id": wa, "provider_id": provider, "revision": "1"}),
                    "SENTINEL-body staged",
                ),
            )
        c.execute(
            "INSERT INTO calendar_slots (owner_id, connection_id, provider_id, occurrence_key,"
            " event_id, connection_generation, status, transparency, all_day, start_utc, end_utc,"
            " has_recurrence, projected_at) VALUES (?, ?, ?, 'o1', ?, 1, 'confirmed', 'busy', 0,"
            " ?, ?, 0, ?)",
            (owner, wa, f"wa:a1{sfx}", f"evt_a1{sfx}", STAMP, LATER, STAMP),
        )

        # notes, profile lines, digest lines, a chat skill, a personal skill
        note(c, owner, f"note_a{sfx}", "note", "model_from_message", (f"evt_a1{sfx}",))
        note(c, owner, f"note_prof{sfx}", "profile", "owner_stated", (f"evt_tg1{sfx}",))
        note(
            c,
            owner,
            f"digest_ab{sfx}",
            "info",
            "chat_digest",
            (f"evt_a2{sfx}", f"evt_b1{sfx}"),
        )
        note(c, owner, f"digest_b{sfx}", "info", "chat_digest", (f"evt_b1{sfx}",))
        note(c, owner, f"note_free{sfx}", "note", "owner_stated", (), history=25)
        c.execute(
            "INSERT INTO chat_skills (owner_id, name, skill_id, description, body, version,"
            " content_hash, turn_id, written_in_tainted_turn, created_at, updated_at)"
            " VALUES (?, 'skill_fw', ?, 'SENTINEL-note d', 'SENTINEL-note b', 1, ?, 't', 0, ?, ?)",
            (owner, f"sk_fw{sfx}", HASH, STAMP, STAMP),
        )
        c.execute(
            "INSERT INTO chat_skill_derivations VALUES (?, ?, ?)",
            (owner, f"sk_fw{sfx}", f"event:evt_a1{sfx}"),
        )
        # AD-35: a trace and a workflow made from one message, with a history text and an index
        # chunk (their runs, signals and review hold no text and are listed below)
        c.execute(
            "INSERT INTO action_traces (owner_id, trace_id, turn_id, status, interface,"
            " resource_id, trace_json, at)"
            " VALUES (?, ?, ?, 'pending', 'telegram', 'chat', '{}', ?)",
            (owner, f"atr_fw{sfx}", f"turn_fw{sfx}", STAMP),
        )
        c.execute(
            "INSERT INTO action_workflows (owner_id, workflow_id, version, state, shape_hash,"
            " effect_class, name, use_when, definition_json, payload_hash, source_trace_id,"
            " created_at) VALUES (?, ?, 1, 'draft', ?, 'reads', 'n', 'u', '{}', ?, ?, ?)",
            (owner, f"aw_fw{sfx}", HASH, HASH, f"atr_fw{sfx}", STAMP),
        )
        for kind, subject in (("trace", f"atr_fw{sfx}"), ("workflow", f"aw_fw{sfx}")):
            c.execute(
                "INSERT INTO action_workflow_derivations VALUES (?, ?, ?, ?)",
                (owner, kind, subject, f"event:evt_a1{sfx}"),
            )
        c.execute(
            "INSERT INTO action_workflow_history (owner_id, workflow_id, version, op, actor,"
            " reason_code, at, detail_text) VALUES (?, ?, 1, 'create', 'system', 'x', ?,"
            " 'SENTINEL-note h')",
            (owner, f"aw_fw{sfx}", STAMP),
        )
        chunk(c, owner, f"chk_awf{sfx}", "workflow", f"awf:aw_fw{sfx}")
        c.execute(
            "INSERT INTO action_workflow_signals"
            " (owner_id, workflow_id, version, kind, at, turn_id)"
            " VALUES (?, ?, 1, 'step_failed', ?, '')",
            (owner, f"aw_fw{sfx}", STAMP),
        )
        c.execute(
            "INSERT INTO action_workflow_reviews (owner_id, workflow_id, state, opened_at,"
            " signal_count) VALUES (?, ?, 'open', ?, 1)",
            (owner, f"aw_fw{sfx}", STAMP),
        )
        c.execute(
            "INSERT INTO skill_versions VALUES (?, 'ps_fw', '1', 'fam', 'learned', 'validated',"
            " ?, 'body', ?, ?)",
            (
                owner,
                json.dumps(
                    {
                        "required_capabilities": [],
                        "body_sha256": HASH,
                        "provenance": {},
                        "personalization": None,
                    }
                ),
                HASH,
                STAMP,
            ),
        )
        c.execute("INSERT INTO skill_pointers VALUES (?, 'ps_fw', 'fam', '1', 0, 1)", (owner,))
        c.execute(
            "INSERT INTO skill_version_support VALUES (?, 'ps_fw', '1', ?)", (owner, f"evt_a1{sfx}")
        )
        # A validated version that is not active and cites chat A, and one that cites the control
        # chat: erased with their event although no pointer names them.
        manifest = json.dumps(
            {
                "required_capabilities": [],
                "body_sha256": HASH,
                "provenance": {},
                "personalization": None,
            }
        )
        for name, event_ref in (("ps_fw", f"evt_a2{sfx}"), ("ps_ctrl", f"evt_tg1{sfx}")):
            version = "2" if name == "ps_fw" else "1"
            c.execute(
                "INSERT INTO skill_versions VALUES (?, ?, ?, 'fam', 'learned', 'validated', ?,"
                " 'body', ?, ?)",
                (owner, name, version, manifest, HASH, STAMP),
            )
            c.execute(
                "INSERT INTO skill_version_support VALUES (?, ?, ?, ?)",
                (owner, name, version, event_ref),
            )
        c.execute(
            "INSERT INTO learning_events (owner_id, learning_event_id, family, kind, recorded_at)"
            " VALUES (?, 'le_fw', 'fam', 'verified_success', ?)",
            (owner, STAMP),
        )
        c.execute(
            "INSERT INTO learning_event_sources VALUES (?, 'le_fw', ?)", (owner, f"evt_a1{sfx}")
        )

        # owner turns and John's replies (citing what the scopes reach)
        citations: dict[str, list[str] | None] = {
            f"evt_tg1{sfx}": [f"event:evt_tg1{sfx}", f"fact:fact_ctrl{sfx}"],
            f"evt_tg2{sfx}": [f"event:evt_a1{sfx}", f"note:note_free{sfx}"],
            f"evt_cli1{sfx}": [f"note:note_a{sfx}", f"fact:fact_a{sfx}"],
            f"evt_app1{sfx}": [f"obligation:obl_a{sfx}", f"reference:{HOST}/start"],
        }
        for eid, cited in citations.items():
            cur = c.execute(
                "INSERT INTO conversation_turns (owner_id, session_id, role, text, event_id,"
                " created_at) VALUES (?, 'ses_fw', 'owner', 'SENTINEL-reply question', ?, ?)",
                (owner, eid, STAMP),
            )
            c.execute(
                "INSERT INTO conversation_turns (owner_id, session_id, role, text, reply_to_seq,"
                " cited_json, plan_json, created_at) VALUES (?, 'ses_fw', 'assistant',"
                " 'SENTINEL-reply answer', ?, ?, '{\"outcome\":\"answered\"}', ?)",
                (owner, cur.lastrowid, json.dumps(cited), STAMP),
            )
        # memory pages
        for page, state, sources in (
            ("owner-profile", "ready", (f"evt_tg1{sfx}",)),
            ("page_a_only", "ready", (f"evt_a1{sfx}",)),
            ("page_a_b", "ready", (f"evt_a1{sfx}", f"evt_b1{sfx}")),
            ("page_stale", "stale", (f"evt_a2{sfx}",)),
        ):
            c.execute(
                "INSERT INTO memory_pages VALUES (?, ?, 1, 0, '{}', ?, ?, ?, ?)",
                (owner, page, '{"p": 1}' if state == "ready" else None, HASH, state, STAMP),
            )
            for source in sources:
                c.execute("INSERT INTO memory_page_sources VALUES (?, ?, ?)", (owner, page, source))
        # Before the actions exist: a retraction cancels every unsent owner notice (039).
        c.execute(
            "INSERT INTO source_retractions VALUES (?, ?, ?, ?)",
            (owner, f"evt_b2{sfx}", f"evt_b1{sfx}", STAMP),
        )
        _actions(c, owner, sfx, ctrl, wa)
        _bookkeeping(c, owner, sfx, wa)


def _bookkeeping(c: sqlite3.Connection, owner: str, sfx: str, wa: str) -> None:
    """Rows in tables the oracle excludes, tied to chat A where that makes sense: if an erasure
    changed one of them by mistake the oracle's "unchanged" check would see it."""
    c.execute(
        "INSERT INTO obligation_events VALUES (?, ?, 1, NULL, 'active', 'SENTINEL-task reason',"
        " ?, '[]', ?)",
        (owner, f"obl_a{sfx}", f"win_a{sfx}", STAMP),
    )
    c.execute(
        "INSERT INTO obligation_links VALUES (?, ?, 'upsert', 'created', ?, 1, ?)",
        (owner, f"win_a{sfx}", f"obl_a{sfx}", STAMP),
    )
    c.execute(
        "INSERT INTO window_events VALUES (?, ?, 0, ?)", (f"win_a{sfx}", owner, f"evt_a1{sfx}")
    )
    c.execute(
        "INSERT INTO event_routes VALUES (?, ?, 'skipped', 'not mail', ?)",
        (owner, f"evt_a2{sfx}", STAMP),
    )
    c.execute(
        "INSERT INTO sent_messages VALUES (?, ?, ?, 'pm_fw', ?, ?)",
        (owner, wa, CHAT_A, f"act_ans_confirmed{sfx}", STAMP),
    )
    c.execute("INSERT INTO owner_command_receipts VALUES (?, 'tg:1:1', ?)", (owner, STAMP))
    c.execute(
        "INSERT INTO mcp_servers (owner_id, name, transport, program, args_json, program_sha256,"
        " env_json, secret_env_json, added_at) VALUES (?, 'notes-srv', 'stdio',"
        " 'synthetic-server', '[]', ?, '{}', '[]', ?)",
        (owner, HASH, STAMP),
    )
    c.execute(
        "INSERT INTO feedback_receipts VALUES (?, 'fk_fw', 'fact', ?, ?, 1, ?)",
        (owner, HASH, f"fact_free{sfx}", STAMP),
    )


def _action(
    c: sqlite3.Connection,
    owner: str,
    action_id: str,
    capability: str,
    template: str | None,
    state: str,
    *,
    cites: str | None = None,
    obligation: str | None = None,
    target: str | None = None,
) -> None:
    n = c.execute("SELECT count(*) FROM actions").fetchone()[0] + 1
    payload = json.dumps({"arguments": {"template": template, "text": "SENTINEL-notice"}})
    evidence = [reference(cites, "wa:x")] if cites else []
    c.execute(
        "INSERT INTO actions (owner_id, action_id, capability, capability_version,"
        " payload_schema_version, policy_revision, logical_effect_key, effect_occurrence,"
        " payload_hash, payload_json, preview, evidence_json, obligation_id, obligation_revision,"
        " state, nonce_hash, attempts, redacted, created_at, expires_at, updated_at,"
        " target_connection_id, target_connection_generation)"
        " VALUES (?, ?, ?, 1, 1, 1, ?, 1, ?, ?, 'SENTINEL-notice preview', ?, ?, ?, ?, ?, 0, 0,"
        " ?, ?, ?, ?, ?)",
        (
            owner,
            action_id,
            capability,
            f"sha256:{n:064x}",
            HASH,
            payload,
            json.dumps(evidence),
            obligation,
            None if obligation is None else 1,
            state,
            HASH,
            STAMP,
            LATER,
            STAMP,
            target,
            None if target is None else 1,
        ),
    )


def _actions(c: sqlite3.Connection, owner: str, sfx: str, ctrl: str, wa: str) -> None:
    a1 = f"evt_a1{sfx}"
    tg1 = f"evt_tg1{sfx}"
    specs: tuple[tuple[str, str, str | None, str, str | None, str | None], ...] = (
        # id, capability, template, state, cites, obligation
        ("ans_ready", "notify_owner", "owner_answer", "ready", None, None),
        ("ans_kns", "notify_owner", "owner_answer", "known_not_sent", None, None),
        ("ans_kns_cites", "notify_owner", "owner_answer", "known_not_sent", a1, None),
        ("ans_kns_ctrl", "notify_owner", "owner_answer", "known_not_sent", tg1, None),
        ("ans_confirmed", "notify_owner", "owner_answer", "confirmed", None, None),
        ("ans_dispatching", "notify_owner", "owner_answer", "dispatching", None, None),
        ("ans_denied_reached", "notify_owner", "owner_answer", "denied", None, f"obl_a{sfx}"),
        ("ans_kns_late", "notify_owner", "owner_answer", "known_not_sent", f"evt_a3{sfx}", None),
        ("rep_kns_late", "notify_owner", "owner_reply", "known_not_sent", f"evt_a3{sfx}", None),
        (
            "ans_kns_ctrl_late",
            "notify_owner",
            "owner_answer",
            "known_not_sent",
            f"evt_app1{sfx}",
            None,
        ),
        (
            "rep_kns_ctrl_late",
            "notify_owner",
            "owner_reply",
            "known_not_sent",
            f"evt_app1{sfx}",
            None,
        ),
        ("ans_unknown", "notify_owner", "owner_answer", "unknown", None, f"obl_a{sfx}"),
        ("cal_unknown_cites", "calendar_create_event", None, "unknown", a1, None),
        ("rep_kns", "notify_owner", "owner_reply", "known_not_sent", None, None),
        ("rep_ready", "notify_owner", "owner_reply", "ready", None, None),
        ("rep_kns_cites", "notify_owner", "owner_reply", "known_not_sent", a1, None),
        ("rep_dispatching", "notify_owner", "owner_reply", "dispatching", None, None),
        ("brief_ready", "notify_owner", "briefing", "ready", None, None),
        ("brief_kns", "notify_owner", "briefing", "known_not_sent", None, None),
        ("item_awaiting", "notify_owner", "briefing_item", "awaiting_approval", None, None),
        ("sites_ready", "notify_owner", "sites_proposal", "ready", None, None),
        ("cal_cites_proposed", "calendar_create_event", None, "proposed", a1, None),
        ("cal_cites_confirmed", "calendar_create_event", None, "confirmed", a1, None),
        ("cal_reached", "calendar_move_event", None, "ready", None, f"obl_a{sfx}"),
        ("cal_ctrl_cites", "calendar_create_event", None, "ready", tg1, None),
    )
    for name, capability, template, state, cites, obligation in specs:
        _action(
            c,
            owner,
            f"act_{name}{sfx}",
            capability,
            template,
            state,
            cites=cites,
            obligation=obligation,
        )
    # Aimed at the WhatsApp connection: trigger 020 cancels it, unredacted, when that is forgotten.
    _action(c, owner, f"act_cal_target_wa{sfx}", "calendar_create_event", None, "ready", target=wa)
    _action(
        c,
        owner,
        f"act_cal_target_wa_sent{sfx}",
        "calendar_create_event",
        None,
        "confirmed",
        target=wa,
    )


# --- the oracle ----------------------------------------------------------------------------------

# Every table an erasure may change, read for one owner. Joined to its store by `STORE_OF_TABLE`.
Snapshot = dict[str, list[tuple[object, ...]]]


def tables_with_owner(conn: sqlite3.Connection) -> list[str]:
    names = [
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            " AND name NOT LIKE '%_fts%' ORDER BY name"
        )
    ]
    keep: list[str] = []
    for name in names:
        cols = [r[1] for r in conn.execute(f"PRAGMA table_info({name})")]
        if "owner_id" in cols:
            keep.append(name)
    return keep


def snapshot(store: Store, owner: str) -> Snapshot:
    out: Snapshot = {}
    with store.db.reader() as conn:
        conn.row_factory = None  # plain tuples
        for table in tables_with_owner(conn):
            out[table] = sorted(
                (
                    tuple(r)
                    for r in conn.execute(f"SELECT * FROM {table} WHERE owner_id = ?", (owner,))  # noqa: S608
                ),
                key=repr,
            )
    return out


def columns(store: Store, table: str) -> list[str]:
    with store.db.reader() as conn:
        return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]


# Owner tables the oracle does not map to a store, each with its reason. `causes` is empty when the
# table must be unchanged by every erasure scope; otherwise the table may change only as a cascade
# or bookkeeping effect of a mapped store (any one of the listed stores must then be non-zero in
# that scope) or of the act itself (`CONNECTION_FORGET`, only in the connection scope).
CONNECTION_FORGET = "connection forget"
UNTOUCHED = "no erasure trigger or sweep writes it; asserted unchanged"
Cause = ErasureStore | str
EXCLUDED_TABLES: dict[str, tuple[str, tuple[Cause, ...]]] = {
    # changed only as bookkeeping or cascade of a mapped store
    "owner_note_derivations": (
        "derivation rows deleted with the note (030) and by the history prune",
        (ErasureStore.NOTES, ErasureStore.PROFILE_LINES, ErasureStore.DIGEST_LINES),
    ),
    "chat_skill_derivations": ("deleted with the chat skill (029)", (ErasureStore.CHAT_SKILLS,)),
    "action_workflow_derivations": (
        "deleted with the trace or the workflow (042)",
        (ErasureStore.ACTION_TRACES, ErasureStore.ACTION_WORKFLOWS),
    ),
    "action_workflow_signals": (
        "deleted with the workflow (042)",
        (ErasureStore.ACTION_WORKFLOWS,),
    ),
    "action_workflow_reviews": (
        "deleted with the workflow (042)",
        (ErasureStore.ACTION_WORKFLOWS,),
    ),
    "chat_skill_history": (
        "text blanked and an erase row added with the chat skill (029)",
        (ErasureStore.CHAT_SKILLS,),
    ),
    "obligation_redactions": (
        "a redaction record inserted for each redacted task (040)",
        (ErasureStore.TASKS_REDACTED,),
    ),
    "skill_activation_audit": (
        "an audit row added when a pointer is suspended (012)",
        (ErasureStore.SKILLS_SUSPENDED,),
    ),
    "skill_catalog_heads": (
        "revision bumped when a pointer is suspended (012)",
        (ErasureStore.SKILLS_SUSPENDED,),
    ),
    "learning_events": (
        "deleted by erase_skill_derivatives (012): named bookkeeping, no text of its own",
        (ErasureStore.SKILL_VERSIONS,),
    ),
    "learning_event_sources": (
        "cascade from learning_events",
        (ErasureStore.SKILL_VERSIONS,),
    ),
    "alias_sources": ("cascade from identity_aliases", (ErasureStore.ALIASES,)),
    "web_site_pages": ("cascade from web_sites", (ErasureStore.WEB_SITES,)),
    "context_versions": ("the epoch counter (D10)", (ErasureStore.MESSAGES,)),
    "context_buffers": ("cache set aside by the epoch (D10)", (ErasureStore.MESSAGES,)),
    "preparations": ("cache set aside by the epoch (D10)", (ErasureStore.MESSAGES,)),
    "specialist_runs": ("cache set aside by the epoch (D10)", (ErasureStore.MESSAGES,)),
    # changed only by the act of forgetting the connection
    "connections": ("the state change itself", (CONNECTION_FORGET,)),
    "jobs": ("pending jobs cancelled by set_connection_state", (CONNECTION_FORGET,)),
    "sync_batches": ("abandoned by the connection's sync triggers", (CONNECTION_FORGET,)),
    "source_sync_state": ("deleted by forget_connection_quarantine", (CONNECTION_FORGET,)),
    "source_cursors": ("deleted by forget_connection_sync", (CONNECTION_FORGET,)),
    # unchanged by every scope
    **{
        name: (UNTOUCHED, ())
        for name in (
            "browser_sites",  # the owner's site settings (AD-42); no message text in it
            "fact_supports",
            "memory_page_sources",
            "skill_version_support",
            "action_workflow_model_calls",
            "action_workflow_removed_shapes",
            "action_workflow_runs",
            "action_receipts",
            "approval_decisions",
            "approval_reissues",
            "confirmation_tokens",
            "conversation_sessions",
            "conversation_windows",
            "dispatch_attempts",
            "entities",
            "episode_skill_pins",
            "episodes",
            "event_routes",
            "fact_slots",
            "fact_supersessions",
            "feedback_receipts",
            "job_watermarks",
            "mcp_calls",
            "mcp_servers",
            "mcp_tools",
            "obligation_events",
            "obligation_links",
            "owner_command_receipts",
            "owners",
            "recovery_action_holds",
            "recovery_holds",
            "recovery_skipped_notices",
            "refused_deletes",
            "rejection_controls",
            "retraction_effects",
            "sent_messages",
            "skill_learning_policy",
            "skill_reviews",
            "skill_validation_reports",
            "source_heads",
            "source_retractions",
            "vector_generations",
            "window_events",
            "workflow_candidate_origins",
            "workflow_discovery_traces",
            "workflow_honing_attempts",
            "workflow_ladder_requests",
            "workflow_runs",
            "workflows",
        )
    },
}

STORE_OF_TABLE: dict[str, tuple[ErasureStore, ...]] = {
    "source_events": (ErasureStore.MESSAGES, ErasureStore.STAGED_RESEARCH),
    "source_bodies": (ErasureStore.MESSAGE_TEXTS,),
    "sync_quarantine": (ErasureStore.QUARANTINE_ROWS,),
    "retrieval_chunks": (
        ErasureStore.CHUNKS,
        ErasureStore.OBSERVATION_CHUNKS,
        ErasureStore.WORKFLOW_CHUNKS,
        ErasureStore.ACTION_WORKFLOW_CHUNKS,
        ErasureStore.MEMORY_ENTRIES,
        ErasureStore.REFERENCE_CHUNKS,
    ),
    "chunk_vectors": (ErasureStore.VECTORS,),
    "workflow_step_snapshots": (ErasureStore.PAGE_REGIONS,),
    "retrieval_documents": (ErasureStore.EVIDENCE_INDEX_ROWS,),
    "conversation_turns": (
        ErasureStore.TURNS,
        ErasureStore.REPLIES_DELETED,
        ErasureStore.REPLIES_BLANKED,
    ),
    "fact_changes": (ErasureStore.FACTS,),
    "identity_aliases": (ErasureStore.ALIASES,),
    "owner_notes": (
        ErasureStore.NOTES,
        ErasureStore.PROFILE_LINES,
        ErasureStore.DIGEST_LINES,
        ErasureStore.DIGEST_LINES_SHARED,
    ),
    "owner_note_history": (ErasureStore.HISTORY_ROWS,),
    "chat_skills": (ErasureStore.CHAT_SKILLS,),
    "action_traces": (ErasureStore.ACTION_TRACES,),
    "action_workflows": (ErasureStore.ACTION_WORKFLOWS,),
    "action_workflow_history": (ErasureStore.ACTION_WORKFLOW_HISTORY,),
    "skill_pointers": (ErasureStore.SKILLS_SUSPENDED,),
    "skill_versions": (ErasureStore.SKILL_VERSIONS,),
    "obligations": (ErasureStore.TASKS_REDACTED,),
    "obligation_steps": (ErasureStore.STEP_LABELS,),
    "runs": (ErasureStore.RUN_OUTPUTS,),
    "memory_pages": (ErasureStore.PAGES_ERASED,),
    "actions": (
        ErasureStore.ANSWERS_CANCELLED,
        ErasureStore.COMMAND_REPLIES_CANCELLED,
        ErasureStore.BRIEFINGS_CANCELLED,
        ErasureStore.ACTIONS_CANCELLED,
        ErasureStore.ACTIONS_REDACTED,
    ),
    "sync_staged_events": (ErasureStore.STAGED_COPIES,),
    "calendar_slots": (ErasureStore.CALENDAR_SLOTS,),
    "web_sites": (ErasureStore.WEB_SITES,),
}

_TEMPLATE_STORE = {
    "owner_answer": ErasureStore.ANSWERS_CANCELLED,
    "owner_reply": ErasureStore.COMMAND_REPLIES_CANCELLED,
    "briefing": ErasureStore.BRIEFINGS_CANCELLED,
    "briefing_item": ErasureStore.BRIEFINGS_CANCELLED,
}

_CORPUS_STORE = {
    "personal": ErasureStore.CHUNKS,
    "observation": ErasureStore.OBSERVATION_CHUNKS,
    "workflow": ErasureStore.WORKFLOW_CHUNKS,
    "memory": ErasureStore.MEMORY_ENTRIES,
    "reference": ErasureStore.REFERENCE_CHUNKS,
}


def _rows(store: Store, snap: Snapshot, table: str) -> list[dict[str, object]]:
    cols = columns(store, table)
    return [dict(zip(cols, row, strict=True)) for row in snap.get(table, [])]


def oracle_counts(store: Store, before: Snapshot, after: Snapshot) -> Counter[ErasureStore]:
    """Rows that changed per store, from two snapshots, through `STORE_OF_TABLE` (it shares no SQL
    with the dry run)."""
    out: Counter[ErasureStore] = Counter()

    def pair(table: str, key: tuple[str, ...]) -> tuple[dict[tuple, dict], dict[tuple, dict]]:
        b = {tuple(r[k] for k in key): r for r in _rows(store, before, table)}
        a = {tuple(r[k] for k in key): r for r in _rows(store, after, table)}
        return b, a

    b, a = pair("source_events", ("event_id",))
    for k, row in b.items():
        if row["retention"] == "retained" and a[k]["retention"] == "erased":
            research = str(row["provider_id"]).startswith(RESEARCH_PROVIDER_PREFIX)
            out[ErasureStore.STAGED_RESEARCH if research else ErasureStore.MESSAGES] += 1
    b, a = pair("source_bodies", ("content_hash",))
    out[ErasureStore.MESSAGE_TEXTS] += len(set(b) - set(a))
    b, a = pair("sync_quarantine", ("connection_id", "provider_id", "revision"))
    out[ErasureStore.QUARANTINE_ROWS] += len(set(b) - set(a))
    b, a = pair("retrieval_chunks", ("chunk_id",))
    for k in set(b) - set(a):
        ref = str(b[k]["source_ref"])
        before_w, after_w = pair("action_workflows", ("workflow_id", "version"))
        gone = {w for w, _ in before_w} - {w for w, _ in after_w}
        if ref.startswith("awf:") and ref.removeprefix("awf:") in gone:  # AD-35: its workflow went
            out[ErasureStore.ACTION_WORKFLOW_CHUNKS] += 1
        else:
            out[_CORPUS_STORE[str(b[k]["corpus"])]] += 1
    b, a = pair("chunk_vectors", ("generation_id", "chunk_id"))
    out[ErasureStore.VECTORS] += len(set(b) - set(a))
    b, a = pair("workflow_step_snapshots", ("run_id", "step_index"))
    out[ErasureStore.PAGE_REGIONS] += len(set(b) - set(a))
    b, a = pair("retrieval_documents", ("event_seq",))
    out[ErasureStore.EVIDENCE_INDEX_ROWS] += len(set(b) - set(a))
    b, a = pair("conversation_turns", ("seq",))
    for k, row in b.items():
        if k not in a:
            out[ErasureStore.TURNS if row["role"] == "owner" else ErasureStore.REPLIES_DELETED] += 1
        elif row["role"] == "assistant" and a[k] != row:
            out[ErasureStore.REPLIES_BLANKED] += 1
    b, a = pair("fact_changes", ("fact_id",))
    out[ErasureStore.FACTS] += sum(1 for k in b if b[k]["erased"] == 0 and a[k]["erased"] == 1)
    b, a = pair("identity_aliases", ("connection_id", "handle"))
    out[ErasureStore.ALIASES] += len(set(b) - set(a))
    b, a = pair("owner_notes", ("note_id",))
    refs: dict[str, set[str]] = defaultdict(set)
    for row in _rows(store, before, "owner_note_derivations"):
        refs[str(row["note_id"])].add(str(row["source_ref"]))
    still_retained = {
        k[0]
        for k, row in pair("source_events", ("event_id",))[1].items()
        if row["retention"] == "retained"
    }
    for k in set(b) - set(a):
        kind = b[k]["kind"]
        out[
            {
                "note": ErasureStore.NOTES,
                "profile": ErasureStore.PROFILE_LINES,
                "info": ErasureStore.DIGEST_LINES,
            }[str(kind)]
        ] += 1
        if kind == "info" and any(
            ref.removeprefix("event:") in still_retained for ref in refs[str(k[0])]
        ):
            out[ErasureStore.DIGEST_LINES_SHARED] += 1
    b, a = pair("owner_note_history", ("seq",))
    for k, row in b.items():
        had_text = row["before_text"] is not None or row["after_text"] is not None
        if had_text and (
            k not in a or (a[k]["before_text"] is None and a[k]["after_text"] is None)
        ):
            out[ErasureStore.HISTORY_ROWS] += 1
    b, a = pair("chat_skills", ("skill_id",))
    out[ErasureStore.CHAT_SKILLS] += len(set(b) - set(a))
    b, a = pair("action_traces", ("trace_id",))
    out[ErasureStore.ACTION_TRACES] += len(set(b) - set(a))
    b, a = pair("action_workflows", ("workflow_id", "version"))
    out[ErasureStore.ACTION_WORKFLOWS] += len(set(b) - set(a))
    b, a = pair("action_workflow_history", ("seq",))
    out[ErasureStore.ACTION_WORKFLOW_HISTORY] += sum(
        1
        for k, row in b.items()
        if row["detail_text"] is not None and (k not in a or a[k]["detail_text"] is None)
    )
    b, a = pair("skill_pointers", ("name",))
    out[ErasureStore.SKILLS_SUSPENDED] += sum(
        1 for k in b if b[k]["active_version"] is not None and a[k]["active_version"] is None
    )
    b, a = pair("skill_versions", ("name", "version"))
    out[ErasureStore.SKILL_VERSIONS] += sum(
        1 for k in b if b[k]["state"] != "erased" and a[k]["state"] == "erased"
    )
    b, a = pair("obligations", ("obligation_id",))
    out[ErasureStore.TASKS_REDACTED] += sum(1 for k in b if b[k] != a[k])
    b, a = pair("obligation_steps", ("step_id",))
    out[ErasureStore.STEP_LABELS] += sum(1 for k in b if b[k] != a[k])
    b, a = pair("runs", ("run_id",))
    out[ErasureStore.RUN_OUTPUTS] += sum(
        1 for k in b if b[k]["output_json"] is not None and a[k]["output_json"] is None
    )
    b, a = pair("memory_pages", ("page_id",))
    out[ErasureStore.PAGES_ERASED] += sum(
        1 for k in b if b[k]["state"] != "erased" and a[k]["state"] == "erased"
    )
    b, a = pair("actions", ("action_id",))
    for k, row in b.items():
        if a[k]["cancel_reason"] != row["cancel_reason"]:  # trigger 020: a forgotten connection
            out[ErasureStore.ACTIONS_CANCELLED] += 1
        elif row["redacted"] == 0 and a[k]["redacted"] == 1:
            if row["state"] != a[k]["state"] and a[k]["state"] == "cancelled":
                template = json.loads(row["payload_json"])["arguments"]["template"]
                out[_TEMPLATE_STORE.get(template, ErasureStore.ACTIONS_CANCELLED)] += 1
            else:
                out[ErasureStore.ACTIONS_REDACTED] += 1
    b, a = pair("sync_staged_events", ("batch_id", "ordinal"))
    out[ErasureStore.STAGED_COPIES] += len(set(b) - set(a))
    b, a = pair("calendar_slots", ("connection_id", "provider_id", "occurrence_key"))
    out[ErasureStore.CALENDAR_SLOTS] += len(set(b) - set(a))
    b, a = pair("web_sites", ("host",))
    out[ErasureStore.WEB_SITES] += len(set(b) - set(a))
    return Counter({s: n for s, n in out.items() if n})


# Excluded tables the world holds no row of for the owner before the erasure, each with the reason.
# They read as *unchecked*: for them "unchanged" proves nothing, so the test lists them apart and
# asserts they really are empty (the list cannot go stale) rather than counting them as passing.
_TRIGGER_WRITTEN = "written only by the erasure trigger itself; checked through its cause"
_TOO_HEAVY = (
    "needs a gateway, approval, recovery, MCP, workflow-discovery or model run to hold a row; no "
    "erasure trigger or sweep names it"
)
UNSEEDED: dict[str, str] = {
    **dict.fromkeys(
        ("action_workflow_model_calls", "action_workflow_removed_shapes", "action_workflow_runs"),
        "AD-35 ledger rows with no text and no erasure rule: written only by a run or a removal",
    ),
    **dict.fromkeys(
        (
            "chat_skill_history",
            "obligation_redactions",
            "skill_activation_audit",
            "context_buffers",
            "preparations",
            "specialist_runs",
        ),
        _TRIGGER_WRITTEN,
    ),
    **dict.fromkeys(
        (
            "action_receipts",
            "approval_decisions",
            "approval_reissues",
            "confirmation_tokens",
            "dispatch_attempts",
            "episode_skill_pins",
            "fact_supersessions",
            "job_watermarks",
            "jobs",
            "mcp_calls",
            "mcp_tools",
            "recovery_action_holds",
            "recovery_holds",
            "recovery_skipped_notices",
            "refused_deletes",
            "rejection_controls",
            "retraction_effects",
            "skill_learning_policy",
            "skill_reviews",
            "skill_validation_reports",
            "source_cursors",
            "source_heads",
            "source_sync_state",
            "workflow_candidate_origins",
            "workflow_discovery_traces",
            "workflow_honing_attempts",
            "workflow_ladder_requests",
        ),
        _TOO_HEAVY,
    ),
}


def compare_counts(
    preview: Mapping[ErasureStore, int], oracle: Mapping[ErasureStore, int]
) -> dict[ErasureStore, tuple[int, int]]:
    """The stores where the preview and the oracle differ, as `store -> (preview, oracle)`. Empty
    when they agree. The deletion record is a file, not a table, and is left out."""
    return {
        store: (preview.get(store, 0), oracle.get(store, 0))
        for store in ErasureStore
        if store is not ErasureStore.MANIFEST_LINES
        and preview.get(store, 0) != oracle.get(store, 0)
    }


def unmapped_tables(store: Store) -> list[str]:
    """Owner-scoped tables that are neither mapped to a store nor excluded with a reason."""
    with store.db.reader() as conn:
        names = tables_with_owner(conn)
    return [n for n in names if n not in STORE_OF_TABLE and n not in EXCLUDED_TABLES]


# --- H5b: a note that rests on the owner's own messages ----------------------------------------

NOTE_N = "note_3fa2c1d0n1"  # the note that is forgotten; owner B has a note with the same ID
NOTE_P = "note_3fa2c1d0p1"  # a profile line from M1
NOTE_Q = "note_3fa2c1d0q1"  # a pinned note from M1
NOTE_R = "note_3fa2c1d0r1"  # a note from M2
SHORT_N = "3fa2c1d0"  # the short ID of every note above; the commands use the longer ones
M1_TEXT = "SENTINEL-body source one, from the paired chat"
M2_TEXT = "SENTINEL-body source two, from the terminal"


def source_ids(sfx: str = "") -> tuple[str, str]:
    return f"evt_m1{sfx}", f"evt_m2{sfx}"


def _owner_turn(c: sqlite3.Connection, owner: str, event_id: str, cited: list[str]) -> None:
    cur = c.execute(
        "INSERT INTO conversation_turns (owner_id, session_id, role, text, event_id, created_at)"
        " VALUES (?, 'ses_fw', 'owner', 'SENTINEL-reply question', ?, ?)",
        (owner, event_id, STAMP),
    )
    c.execute(
        "INSERT INTO conversation_turns (owner_id, session_id, role, text, reply_to_seq,"
        " cited_json, plan_json, created_at) VALUES (?, 'ses_fw', 'assistant',"
        ' \'SENTINEL-reply answer\', ?, ?, \'{"outcome":"answered","tainted":false}\', ?)',
        (owner, cur.lastrowid, json.dumps(cited), STAMP),
    )


def add_note_sources(store: Store, *, sources: tuple[str, ...] = ("m1", "m2")) -> None:
    """Add, for both owners, a note N resting on owner chat turns M1 (Telegram) and M2 (terminal),
    and everything else that rests on them (design 5 of the H5b brief). The base world is
    untouched: new IDs only, and the notes of the two owners share their IDs."""
    with store.writer.transaction() as c:
        for owner, ctrl, sfx in ((OWNER, CTRL, ""), (OTHER, OTHER_CTRL, "_b")):
            _seed_note_sources(c, owner, ctrl, sfx, sources)


def _seed_note_sources(
    c: sqlite3.Connection, owner: str, ctrl: str, sfx: str, sources: tuple[str, ...]
) -> None:
    m1, m2 = source_ids(sfx)
    event(c, owner, m1, ctrl, f"owner_command:chat:m1{sfx}", CTRL_CHAT, M1_TEXT)
    event(c, owner, m2, ctrl, f"owner_command:chat:m2{sfx}", CLI_CHAT, M2_TEXT)
    event(c, owner, f"evt_m3{sfx}", ctrl, f"owner_command:chat:m3{sfx}", CTRL_CHAT, None)
    _owner_turn(c, owner, m1, [f"event:{m1}", f"note:{NOTE_N}"])
    _owner_turn(c, owner, m2, [f"note:{NOTE_R}"])
    # a later turn whose reply cited M1: blanked, not deleted
    _owner_turn(c, owner, f"evt_m3{sfx}", [f"event:{m1}", f"note:{NOTE_N}"])
    refs = tuple({"m1": m1, "m2": m2}[s] for s in sources)
    note(c, owner, NOTE_N, "note", "model_from_message", refs, history=2)
    note(c, owner, NOTE_P, "profile", "model_from_message", (m1,), history=1)
    note(c, owner, NOTE_Q, "note", "owner_stated", (m1,), history=1)
    note(c, owner, NOTE_R, "note", "model_from_message", (m2,), history=1)
    # a task the owner made in the turn of M1: its evidence cites the message
    c.execute(
        "INSERT INTO obligations (obligation_id, owner_id, creation_key, connection_id,"
        " resource_id, kind, title, state, tentative, due_json, evidence_json, revision,"
        " next_action, closure, receipt_id, created_at, updated_at, origin)"
        " VALUES (?, ?, ?, ?, ?, 'other', 'SENTINEL-task title', 'active', 0, ?, ?, 1,"
        " 'SENTINEL-task next', 'owner_verified', NULL, ?, ?, 'owner')",
        (
            f"obl_t{sfx}",
            owner,
            f"sha256:{91:032x}{ord(owner[-1]):032x}",
            ctrl,
            CTRL_CHAT,
            json.dumps({"end": LATER, "zone": "Europe/Brussels", "label": "Friday"}),
            json.dumps([reference(m1, "owner_command:chat:m1")]),
            STAMP,
            STAMP,
        ),
    )
    c.execute(
        "INSERT INTO chat_skills (owner_id, name, skill_id, description, body, version,"
        " content_hash, turn_id, written_in_tainted_turn, created_at, updated_at)"
        " VALUES (?, 'skill_m1', ?, 'SENTINEL-note d', 'SENTINEL-note b', 1, ?, 't', 0, ?, ?)",
        (owner, f"sk_m1{sfx}", HASH, STAMP, STAMP),
    )
    c.execute(
        "INSERT INTO chat_skill_derivations VALUES (?, ?, ?)", (owner, f"sk_m1{sfx}", f"event:{m1}")
    )
    c.execute("INSERT INTO fact_slots VALUES (?, 'ent_fw', 'plays', 1, ?)", (owner, STAMP))
    c.execute(
        "INSERT INTO fact_changes (fact_id, owner_id, subject_id, predicate, revision,"
        " mutation_key, payload_hash, operation, observed_at, recorded_at, payload_json, erased)"
        " VALUES (?, ?, 'ent_fw', 'plays', 1, ?, ?, 'assert', ?, ?, '{\"v\": 1}', 0)",
        (f"fact_m1{sfx}", owner, f"m_fact_m1{sfx}", HASH, STAMP, STAMP),
    )
    c.execute("INSERT INTO fact_supports VALUES (?, ?, ?)", (owner, f"fact_m1{sfx}", m1))
    # unsent notices of every template, in the states an erasure treats differently
    for name, template, state, cites in (
        ("ans_ready", "owner_answer", "ready", None),
        ("ans_kns_m1", "owner_answer", "known_not_sent", m1),
        ("rep_ready", "owner_reply", "ready", None),
        ("rep_kns", "owner_reply", "known_not_sent", None),
        ("rep_kns_m1", "owner_reply", "known_not_sent", m1),
        ("brief_ready", "briefing", "ready", None),
        ("item_awaiting", "briefing_item", "awaiting_approval", None),
    ):
        _action(c, owner, f"act_m_{name}{sfx}", "notify_owner", template, state, cites=cites)

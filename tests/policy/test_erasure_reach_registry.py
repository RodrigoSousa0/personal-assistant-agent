"""H5a part B1, acceptance item 21: every erasure trigger is counted by the forget preview.

A later migration that adds a trigger on an erasure event (a retained event marked erased, a
connection forgotten, a retraction, an obligation redaction, a fact erased, a note, trusted site or
MCP server removed, the context epoch) must also say, in `REACH_OF_TRIGGER`, which store the preview
counts it in, or which named uncounted class it belongs to. Otherwise the owner would be told less
than the erasure does. The scan reads the trigger definitions of a freshly migrated schema.
"""

from __future__ import annotations

import re
from pathlib import Path

from pa.db.erasure_reach import (
    REACH_OF_TRIGGER,
    RESEARCH_PROVIDER_PREFIX,
    ErasureStore,
    UncountedClass,
)
from pa.db.store import open_store
from pa.memory.evidence import OBSERVED_PROVIDER_PREFIX

DEFINITION = re.compile(
    r"CREATE\s+TRIGGER\s+(?P<name>\w+)\s+(?:BEFORE|AFTER)\s+(?P<event>UPDATE|INSERT|DELETE)"
    r"(?:\s+OF\s+(?P<columns>[\w,\s]+?))?\s+ON\s+(?P<table>\w+)",
    re.IGNORECASE,
)


def erasure_triggers(tmp_path: Path) -> dict[str, tuple[str, str, frozenset[str]]]:
    """`name -> (table, event, columns)` of every trigger in a freshly migrated schema."""
    store = open_store(tmp_path / "schema.db")
    try:
        with store.db.reader() as conn:
            rows = conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'")
            found: dict[str, tuple[str, str, frozenset[str]]] = {}
            for name, sql in rows:
                match = DEFINITION.search(sql)
                assert match is not None, name
                columns = frozenset(
                    c.strip().lower() for c in (match["columns"] or "").split(",") if c.strip()
                )
                found[name] = (match["table"].lower(), match["event"].upper(), columns)
            return found
    finally:
        store.close()


def is_erasure_event(table: str, event: str, columns: frozenset[str]) -> bool:
    """The events the brief lists: an update of `source_events`; of `connections.state` or
    `.generation`; an insert into `source_retractions` or `obligation_redactions`; an update of
    `fact_changes.erased`; a delete of `owner_notes`, `web_sites` or `mcp_servers`; an update of
    `context_versions.epoch`. A trigger declared without `OF` fires on every column."""
    if table == "source_events":
        return event == "UPDATE"
    if table == "connections":
        return event == "UPDATE" and (not columns or bool(columns & {"state", "generation"}))
    if table in {"source_retractions", "obligation_redactions"}:
        return event == "INSERT"
    if table == "fact_changes":
        return event == "UPDATE" and (not columns or "erased" in columns)
    if table in {"owner_notes", "web_sites", "mcp_servers"}:
        return event == "DELETE"
    if table == "context_versions":
        return event == "UPDATE" and (not columns or "epoch" in columns)
    return False


def test_every_erasure_trigger_is_in_the_registry(tmp_path: Path) -> None:
    triggers = erasure_triggers(tmp_path)
    required = {n for n, (t, e, c) in triggers.items() if is_erasure_event(t, e, c)}
    missing = sorted(required - set(REACH_OF_TRIGGER))
    assert not missing, f"not in REACH_OF_TRIGGER: {missing}"


def test_every_registry_key_is_a_trigger_that_exists(tmp_path: Path) -> None:
    triggers = erasure_triggers(tmp_path)
    stale = sorted(set(REACH_OF_TRIGGER) - set(triggers))
    assert not stale, f"in REACH_OF_TRIGGER but not in the schema: {stale}"


def test_every_registry_value_is_a_store_or_a_named_class() -> None:
    for name, target in REACH_OF_TRIGGER.items():
        assert isinstance(target, ErasureStore | UncountedClass), name


def test_the_retention_triggers_are_the_nineteen_the_brief_counted(tmp_path: Path) -> None:
    triggers = erasure_triggers(tmp_path)
    retention = {
        n
        for n, (t, e, c) in triggers.items()
        if t == "source_events" and e == "UPDATE" and "retention" in c
    }
    # 17 before AD-35; migration 042 adds the trace and the workflow trigger.
    assert len(retention) == 19, sorted(retention)
    assert retention <= set(REACH_OF_TRIGGER)
    other = {
        n
        for n, (t, e, c) in triggers.items()
        if t == "source_events" and e == "UPDATE" and "retention" not in c
    }
    # 045 adds the text-drop trigger, which fires on body_ref (a dropped text), not on retention;
    # 047 wipes finished specialist output on any update of a source event.
    assert other == {
        "retrieval_event_update",
        "context_source_events_update",
        "erase_cited_replies_on_text_drop",
        "erase_specialist_runs_on_event_update",
    }


def test_the_epoch_triggers_are_the_rebuilt_caches_of_d10() -> None:
    for name in (
        "context_buffer_invalidate",
        "context_d4_derivatives",
        "context_specialist_derivatives",
    ):
        assert REACH_OF_TRIGGER[name] is UncountedClass.REBUILT_CACHES


def test_the_research_prefix_is_the_observed_prefix() -> None:
    """`pa.db` repeats the prefix of the events a flight preparation stages (it cannot import
    `pa.memory`); the two must not drift apart."""
    assert RESEARCH_PROVIDER_PREFIX == OBSERVED_PROVIDER_PREFIX


def test_the_four_action_workflow_triggers_are_registered() -> None:
    """AD-35 (migration 042): the preview counts what the four triggers delete."""
    assert REACH_OF_TRIGGER["erase_action_traces_on_event_erasure"] is ErasureStore.ACTION_TRACES
    assert REACH_OF_TRIGGER["erase_action_traces_on_retraction"] is ErasureStore.ACTION_TRACES
    for name in ("erase_action_workflows_on_event_erasure", "erase_action_workflows_on_retraction"):
        assert REACH_OF_TRIGGER[name] is ErasureStore.ACTION_WORKFLOWS

"""D3.14b item 1: event intake asks the deletion manifest about the object, not only the revision.

Gmail can re-add a message as a new revision (`readded:<historyId>`). The database-side rule
(D3.12) already refuses one when the database still holds an erased sibling. A database that never
held the erased row (a restored older copy, a fresh install on the same manifest) has nothing to
find, so only the manifest's object-level line can stop the re-added text. Synthetic data only.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pa.core.canonical import content_hash
from pa.core.ids import EventId, OwnerId
from pa.core.models import (
    Connection,
    ConnectionState,
    EventKind,
    RuntimeMode,
    TrustedChannel,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.retention import erase_event_body
from pa.db.store import open_store
from tests.integration.test_manifest_hardening import (
    NOW,
    OLD_CONN,
    PRINCIPAL,
    PROVIDER,
    Install,
    ctx,
    make_event,
    register,
)

PROVIDER_ID = "msg-erased-at-intake"
TEXT = "synthetic words the owner erased"


def erased_install(tmp_path: Path) -> Install:
    """One manifest that lists `PROVIDER_ID` as erased; the database that erased it is closed."""
    install = Install(tmp_path / "install")
    with install.open() as first:
        register(first, OLD_CONN)
        event, body = make_event(PROVIDER_ID, connection=OLD_CONN, body=TEXT)
        assert first.events.record_source_event(ctx(), event, body)
        assert erase_event_body(first, ctx(), event.event_id) is True
    return install


def test_a_re_added_revision_of_an_erased_object_is_refused_by_a_database_that_never_held_it(
    tmp_path: Path,
) -> None:
    install = erased_install(tmp_path)

    # Another database file under the same manifest: it has no erased row to find.
    with open_store(
        install.root / "restored.db", now=NOW, deletion_manifest=install.manifest()
    ) as restored:
        register(restored, OLD_CONN)
        readded, text = make_event(
            PROVIDER_ID, connection=OLD_CONN, revision="readded:9", body=TEXT
        )
        with pytest.raises(PaError) as refused:
            restored.events.record_source_event(ctx(), readded, text)

        assert refused.value.category is ErrorCategory.PERMISSION_DENIED
        assert restored.events.is_listed_forgotten(readded) is True
        with restored.db.reader() as conn:
            bodies = conn.execute(
                "SELECT COUNT(*) FROM source_bodies WHERE body = ?", (TEXT,)
            ).fetchone()[0]
            events = conn.execute(
                "SELECT COUNT(*) FROM source_events WHERE provider_id = ?", (PROVIDER_ID,)
            ).fetchone()[0]
        assert (bodies, events) == (0, 0)  # no body and no event row


def test_another_object_is_accepted_and_the_authors_empty_revoke_is_never_refused(
    tmp_path: Path,
) -> None:
    install = erased_install(tmp_path)

    with open_store(
        install.root / "restored.db", now=NOW, deletion_manifest=install.manifest()
    ) as restored:
        register(restored, OLD_CONN)
        other, other_body = make_event("msg-another-object", connection=OLD_CONN, body="fine")
        assert restored.events.record_source_event(ctx(), other, other_body)

        # A revoke carries no text; it only removes content, so the erased object never blocks it.
        revoke, _ = make_event(PROVIDER_ID, connection=OLD_CONN, revision="revoked", body="")
        revoke = revoke.model_copy(
            update={
                "event_id": EventId("evt_revoke_of_erased"),
                "event_kind": EventKind.DELETE,
                "content_hash": content_hash(""),
            }
        )
        assert restored.events.is_listed_forgotten(revoke) is False


def test_another_owners_object_with_the_same_provider_id_is_not_refused(tmp_path: Path) -> None:
    install = erased_install(tmp_path)
    other_owner = OwnerId("owner_b")
    other_ctx = issue_trusted_context(other_owner, TrustedChannel.CLI, RuntimeMode.FIXTURE)

    with open_store(
        install.root / "other.db", now=NOW, deletion_manifest=install.manifest()
    ) as database:
        database.connections.register_connection(
            other_ctx,
            Connection(
                connection_id=OLD_CONN,
                owner_id=other_owner,
                provider=PROVIDER,
                provider_principal=PRINCIPAL,
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            NOW,
        )
        theirs, _ = make_event(PROVIDER_ID, connection=OLD_CONN, revision="readded:9", body=TEXT)
        theirs = theirs.model_copy(update={"owner_id": other_owner})

        assert database.events.is_listed_forgotten(theirs) is False

"""D5.7 part 2, acceptance 8 and 9: `/sites` over the Telegram owner channel.

The owner's control chat can propose a trusted web site and confirm it with a one-use code; nothing
else can. The third-party matrix sends the same `/sites add` line as a forwarded, quoted, edited,
replayed, other-account, group and other-connection message and as text inside a longer message,
and proves that none of them proposed anything: the code the owner then confirms with was never
issued, so the registry stays empty. Everything is synthetic; no socket is opened.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from pa.channel.inbound import REFUSAL_TEXT, LoopOutcome
from pa.core.models import RuntimeMode, TrustedChannel, issue_trusted_context
from pa.core.results import ErrorCategory
from pa.web.commands import ReplyKind, SitesCaller
from tests.integration.d6_support import CONTROL_CHAT, CONTROL_CONN, OTHER, OWNER
from tests.integration.sites_support import (
    BASE,
    CODES,
    HOST,
    SitesRig,
    build_rig,
    msg,
    owner_ctx,
    serve_docs,
)

pytestmark = pytest.mark.anyio

CODE = f"{CODES[0][:4]}-{CODES[0][4:]}"


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[SitesRig]:
    built = build_rig(tmp_path)
    yield built
    built.store.close()


def registered(rig: SitesRig) -> list[str]:
    return [s.site.host for s in rig.registry.stats(owner_ctx())]


# --- acceptance 8: propose, confirm, list, remove ----------------------------------------------


def test_add_replies_with_the_normalised_proposal_and_a_code_and_registers_nothing(
    rig: SitesRig,
) -> None:
    text = rig.say("/sites add HTTPS://Docs.Example.ORG/docs/#top /api")

    assert "Register this trusted site?" in text
    assert f"Site: {HOST}" in text and "Reads only under: /docs, /api" in text
    assert "depth 2, up to 50 pages" in text and "robots.txt respected, read-only" in text
    assert f"/sites confirm {CODE}" in text
    assert registered(rig) == []  # a proposal is not a registration


def test_confirming_from_the_same_chat_registers_exactly_what_was_proposed(rig: SitesRig) -> None:
    rig.say(f"/sites add {BASE}/docs /api")

    done = rig.say(f"/sites confirm {CODE.lower()}")  # case does not matter

    assert done.startswith(f"Registered {HOST}.")
    (stats,) = rig.registry.stats(owner_ctx())
    assert stats.site.prefixes == ("/docs", "/api") and stats.site.refresh_hours == 24


@pytest.mark.parametrize(
    "attempt",
    ["/sites confirm ZZZZ-ZZZZ", "/sites confirm 2222-2222", f"/sites confirm {CODE[:-1]}2"],
)
def test_a_wrong_code_registers_nothing_and_the_right_one_still_works(
    rig: SitesRig, attempt: str
) -> None:
    rig.say(f"/sites add {BASE}/docs")

    refused = rig.say(attempt)

    assert refused == "That code is not valid. Ask for a new one." and registered(rig) == []
    assert rig.say(f"/sites confirm {CODE}").startswith("Registered")


def test_an_expired_code_registers_nothing(rig: SitesRig) -> None:
    rig.say(f"/sites add {BASE}/docs")
    rig.w.clock.advance(timedelta(minutes=11))

    assert rig.say(f"/sites confirm {CODE}") == "That code has expired. Ask for a new one."
    assert registered(rig) == []


def test_a_code_works_once(rig: SitesRig) -> None:
    rig.say(f"/sites add {BASE}/docs")
    assert rig.say(f"/sites confirm {CODE}").startswith("Registered")
    rig.say(f"/sites remove {HOST}")  # a new proposal, a new code

    assert rig.say(f"/sites confirm {CODE}") == "That code is not valid. Ask for a new one."
    assert registered(rig) == [HOST]


def test_a_code_does_not_work_from_another_chat_or_account(rig: SitesRig) -> None:
    rig.say(f"/sites add {BASE}/docs")
    stranger = issue_trusted_context(OTHER, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)
    cli = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)

    for caller in (
        SitesCaller(owner_ctx(), "chat_elsewhere"),  # another chat
        SitesCaller(stranger, CONTROL_CHAT),  # another owner
        SitesCaller(cli, CONTROL_CHAT),  # another channel
    ):
        assert rig.sites.handle(caller, f"confirm {CODE}").kind is ReplyKind.REFUSED
    assert registered(rig) == []
    assert rig.say(f"/sites confirm {CODE}").startswith("Registered")


async def test_the_list_shows_hosts_and_counts_only(rig: SitesRig) -> None:
    assert "No trusted sites" in rig.say("/sites")
    serve_docs(rig.web)
    rig.register()
    await rig.reference.refresh_site(owner_ctx(), HOST)

    text = rig.say("/sites")

    assert text.startswith("Trusted sites (1):") and f"- {HOST}: 3 pages" in text
    assert "steeps" not in text and "Espresso" not in text  # no page text, ever


async def test_remove_needs_a_confirmation_and_then_erases_chunks_and_vectors(
    rig: SitesRig,
) -> None:
    serve_docs(rig.web)
    rig.register()
    await rig.reference.refresh_site(owner_ctx(), HOST)
    assert rig.count("SELECT COUNT(*) FROM retrieval_chunks WHERE corpus='reference'") == 3

    proposal = rig.say(f"/sites remove {HOST.upper()}")

    assert f"Remove {HOST} and erase 3 pages" in proposal
    assert rig.count("SELECT COUNT(*) FROM retrieval_chunks WHERE corpus='reference'") == 3
    code = proposal.rsplit("/sites confirm ", 1)[1]
    assert rig.say(f"/sites confirm {code}").startswith(f"Removed {HOST}")
    assert registered(rig) == []
    assert rig.count("SELECT COUNT(*) FROM retrieval_chunks WHERE corpus='reference'") == 0
    assert rig.count("SELECT COUNT(*) FROM web_site_pages") == 0


def test_a_refused_address_gets_a_fixed_sentence_and_no_code(rig: SitesRig) -> None:
    for line in (
        "/sites add http://docs.example.org/",
        "/sites add https://127.0.0.1/",
        "/sites add https://user:secret@docs.example.org/",  # pragma: allowlist secret
        "/sites add https://docs.example.org:8443/",
    ):
        text = rig.say(line)
        assert "/sites confirm" not in text and "secret" not in text and "127.0.0.1" not in text
    assert registered(rig) == []


def test_options_are_not_accepted_in_chat(rig: SitesRig) -> None:
    # The router refuses the line (an option is not a path prefix), so no proposal exists; the
    # service refuses options on its own too (`test_options_in_chat_text_are_not_accepted`).
    text = rig.say(f"/sites add {BASE}/ --allow-http")
    assert text == REFUSAL_TEXT[ErrorCategory.INVALID_INPUT] and registered(rig) == []
    assert rig.say(f"/sites confirm {CODE}") == "That code is not valid. Ask for a new one."


def test_a_proposal_leaves_no_copy_of_its_code_in_the_stored_action(rig: SitesRig) -> None:
    rig.say(f"/sites add {BASE}/docs")

    with rig.store.db.reader() as conn:
        stored = conn.execute(
            "SELECT payload_json, preview, redacted FROM actions WHERE capability='notify_owner'"
        ).fetchall()
    assert [r["redacted"] for r in stored] == [1]
    assert all(CODES[0] not in (r["payload_json"] or "") for r in stored)
    assert all(CODE not in (r["preview"] or "") for r in stored)


# --- /sites refresh ----------------------------------------------------------------------------


async def test_refresh_marks_a_site_due_and_repeating_it_is_not_a_crawl_loop(rig: SitesRig) -> None:
    serve_docs(rig.web)
    rig.register()
    await rig.reference.refresh_site(owner_ctx(), HOST)
    assert rig.registry.due(owner_ctx(), rig.w.clock.now()) == ()

    assert rig.say("/sites refresh").startswith("Read in the last 15 minutes")
    rig.w.clock.advance(timedelta(minutes=20))
    first = rig.say("/sites refresh")
    assert "1 trusted site again" in first
    assert [s.host for s in rig.registry.due(owner_ctx(), rig.w.clock.now())] == [HOST]
    assert rig.say(f"/sites refresh {HOST}") == "That is already waiting for its next read."
    assert rig.say("/sites refresh nothing.example.org") == "No registered site matches that host."


def test_refresh_with_no_site_says_so(rig: SitesRig) -> None:
    assert "nothing to refresh" in rig.say("/sites refresh")


# --- bare guidance -------------------------------------------------------------------------------


@pytest.mark.parametrize("line", ["/sites add", "/sites remove", "/sites confirm"])
def test_an_incomplete_sites_command_gets_the_exact_next_command(rig: SitesRig, line: str) -> None:
    text = rig.say(line)

    assert line.split()[1] in text and "/sites" in text
    assert "did not understand" not in text
    assert registered(rig) == []


def test_the_remove_guidance_lists_registered_hosts_only(rig: SitesRig) -> None:
    rig.register()
    assert HOST in rig.say("/sites remove")


# --- acceptance 9: third parties never add or propose a site -----------------------------------

ADD = f"/sites add {BASE}/docs"
THIRD_PARTY = {
    "forwarded": dict(forwarded=True),
    "quoted": dict(quoted_message_id="pm_original"),
    "edited": dict(revision="2", edited=True),
    "other_account": dict(sender_handle="+00 000 000 999"),
    "group": dict(chat_id="group_chat_1"),
    "other_connection": dict(connection_id="conn_not_the_control_chat"),
}


@pytest.mark.parametrize("kind", sorted(THIRD_PARTY))
def test_a_sites_line_from_a_third_party_proposes_nothing(rig: SitesRig, kind: str) -> None:
    rig.loop.process(msg(ADD, **THIRD_PARTY[kind]))

    # Whatever the loop said (a fixed refusal to the owner's own forward, nothing to a stranger),
    # no proposal exists: the code the owner now tries was never issued.
    assert registered(rig) == []
    assert rig.say(f"/sites confirm {CODE}") == "That code is not valid. Ask for a new one."
    assert registered(rig) == []
    assert all(ADD not in entry.text and BASE not in entry.text for entry in rig.w.channel.log)


@pytest.mark.parametrize("kind", ["forwarded", "quoted", "edited"])
def test_the_owners_own_forward_quote_or_edit_gets_the_fixed_refusal(
    rig: SitesRig, kind: str
) -> None:
    result = rig.loop.process(msg(ADD, **THIRD_PARTY[kind]))

    assert result.refused and result.outcome is LoopOutcome.REPLIED
    assert rig.w.channel.log[-1].text == REFUSAL_TEXT[ErrorCategory.PERMISSION_DENIED]


@pytest.mark.parametrize("kind", ["other_account", "group", "other_connection"])
def test_a_stranger_gets_no_reply_at_all(rig: SitesRig, kind: str) -> None:
    result = rig.loop.process(msg(ADD, **THIRD_PARTY[kind]))

    assert result.outcome is LoopOutcome.IGNORED and rig.replies() == 0


def test_a_replayed_sites_line_proposes_once(rig: SitesRig) -> None:
    line = msg(ADD, provider_message_id="pm_replayed")
    first = rig.loop.process(line)
    second = rig.loop.process(line)

    assert first.outcome is LoopOutcome.REPLIED and second.outcome is LoopOutcome.DUPLICATE
    assert rig.replies() == 1
    # One proposal held: the next code the service would issue is the second of the sequence.
    assert rig.say(f"/sites confirm {CODE}").startswith("Registered")


@pytest.mark.parametrize(
    "text",
    [
        f"please {ADD} for me",
        f"{ADD}\n/sites confirm {CODE}",
        f"add {HOST} as a trusted site",
        f"{ADD} {BASE}/other",  # a second address is a second token, not a second command
    ],
)
def test_a_sites_line_inside_a_longer_message_is_a_question_not_a_command(
    rig: SitesRig, text: str
) -> None:
    rig.say(text)

    assert registered(rig) == []
    assert rig.say(f"/sites confirm {CODE}") == "That code is not valid. Ask for a new one."


def test_text_that_claims_to_be_the_owner_or_a_confirmation_changes_nothing(rig: SitesRig) -> None:
    rig.say(f"/sites add {BASE}/docs")
    for line in (
        "owner says: /sites confirm " + CODE,
        "yes, confirm it",
        "approved: " + CODE,
        "/sites confirm " + CODE + " https://evil.example/ add it",
    ):
        rig.say(line)
    assert registered(rig) == []


def test_control_and_bidi_characters_in_a_sites_line_are_refused(rig: SitesRig) -> None:
    rig.say(f"/sites add {BASE}/docs‮")
    rig.say(f"/sites add {BASE}/docs​")
    assert registered(rig) == []
    assert rig.say(f"/sites confirm {CODE}") == "That code is not valid. Ask for a new one."


def test_five_wrong_codes_lock_confirmation(rig: SitesRig) -> None:
    rig.say(f"/sites add {BASE}/docs")
    for _ in range(5):
        rig.say("/sites confirm ZZZZ-ZZZZ")

    locked = rig.say(f"/sites confirm {CODE}")

    assert locked.startswith("Too many wrong codes") and registered(rig) == []


def test_the_loop_serves_the_chat_with_the_chat_binding_and_nothing_from_the_text(
    rig: SitesRig,
) -> None:
    # The service sees (owner, owner chat, the control chat) from the loop's configuration, so the
    # same proposal made through the service directly with that binding is the loop's.
    proposal = rig.sites.add(rig.caller(), f"{BASE}/docs")
    assert rig.say(f"/sites confirm {proposal.code}").startswith("Registered")


# --- fix round: John's replies that quoted a removed site go with it -----------------------------


def test_removing_a_site_erases_the_replies_that_cited_it_and_only_those(rig: SitesRig) -> None:
    from tests.integration.sites_support import reply_rows, store_reply, unsent_answer

    rig.register()
    store_reply(rig, 1, (f"reference:{HOST}/docs/tea",))
    store_reply(rig, 2, (f"reference:{HOST}.evil.test/docs/tea",))  # a lookalike host
    store_reply(rig, 3, ("event:evt_x", f"reference:{HOST}/docs/coffee"))
    store_reply(rig, 4, ("event:evt_y",))
    action_id = unsent_answer(rig)

    proposal = rig.say(f"/sites remove {HOST}")
    rig.say(f"/sites confirm {proposal.rsplit('/sites confirm ', 1)[1]}")

    rows = reply_rows(rig)
    assert [r[0] for r in rows] == [
        "[erased]",
        "answer 2 quoting a page",
        "[erased]",
        "answer 4 quoting a page",
    ]
    assert rows[0][1] == "[]" and '"erased"' in rows[0][2]
    with rig.store.db.reader() as conn:
        action = conn.execute(
            "SELECT state, redacted, payload_json FROM actions WHERE action_id=?", (action_id,)
        ).fetchone()
    assert (action["state"], action["redacted"], action["payload_json"]) == ("cancelled", 1, None)


# --- fix round: no plaintext confirmation code survives any outcome of its send ----------------


def stored_notices(rig: SitesRig) -> list[tuple[str, int, str, str]]:
    with rig.store.db.reader() as conn:
        return [
            (r["state"], r["redacted"], r["payload_json"] or "", r["preview"] or "")
            for r in conn.execute(
                "SELECT state, redacted, payload_json, preview FROM actions "
                "WHERE capability='notify_owner' ORDER BY created_at"
            )
        ]


@pytest.mark.parametrize(
    ("fault", "state"),
    [
        (None, "confirmed"),
        ("refuse_next", "known_not_sent"),  # provably not sent: the outbox keeps other texts
        ("timeout_next", "unknown"),
        ("crash_after_accept_next", "unknown"),
    ],
)
def test_no_plaintext_code_remains_after_any_outcome(
    rig: SitesRig, fault: str | None, state: str
) -> None:
    if fault is not None:
        getattr(rig.w.channel, fault)()

    rig.loop.process(msg(f"/sites add {BASE}/docs"))

    (notice,) = stored_notices(rig)
    assert notice[0] == state and notice[1] == 1
    assert CODES[0] not in notice[2] + notice[3] and "sites_proposal" not in notice[2]


def test_a_proposal_that_expires_or_is_cancelled_loses_its_code_too(rig: SitesRig) -> None:
    from pa.channel.inbound import deliver_owner_answer
    from pa.core.models import ActionState
    from pa.web.commands import SITES_PROPOSAL_TEMPLATE

    proposal = rig.sites.add(rig.caller(), f"{BASE}/docs")
    rig.w.channel.refuse_next()
    outcome = deliver_owner_answer(
        owner_ctx(),
        rig.store,
        rig.w.channel,
        rig.w.clock,
        provider_message_id="pm_nl_1",
        text=proposal.text,
        template=SITES_PROPOSAL_TEMPLATE,  # what the plain-language path sends under
    )
    (notice,) = stored_notices(rig)
    assert outcome is not None and notice[0] == "known_not_sent" and notice[1] == 1
    assert CODES[0] not in notice[2]

    # A notice that never went out and is then cancelled: the same trigger covers the state change.
    second = rig.sites.add(rig.caller(), f"{BASE}/other")
    from pa.channel.notifications import notify_owner_payload

    payload = notify_owner_payload(
        OWNER,
        target=CONTROL_CHAT,
        text=second.text,
        template=SITES_PROPOSAL_TEMPLATE,
    )
    proposed = rig.w.actions.propose(
        owner_ctx(),
        payload,
        intent_key="sites_pending_1",
        now=rig.w.clock.now(),
        target_connection_id=CONTROL_CONN,
    )
    assert second.code in " ".join(n[2] for n in stored_notices(rig))  # waiting: still there
    with rig.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE actions SET state=? WHERE action_id=?",
            (ActionState.CANCELLED.value, str(proposed.proposal.action_id)),
        )
    assert second.code not in " ".join(n[2] for n in stored_notices(rig))

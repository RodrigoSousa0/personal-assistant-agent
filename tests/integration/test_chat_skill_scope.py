"""S0b acceptance (AD-30 5.1): the `chat` skill scope — text only, no capability, history on every
write, and invisible to intake selection, episode pins and the procedure catalog."""

from __future__ import annotations

from typing import Any

import pytest

from pa.core.models import ObligationKind, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.core.tokens import estimate_tokens
from pa.skills.registry import (
    CHAT_HISTORY_PER_SKILL,
    MAX_CHAT_SKILL_DESCRIPTION,
    MAX_CHAT_SKILL_TOKENS,
    MAX_CHAT_SKILLS,
    SkillRegistry,
    SkillScope,
    parse_chat_skill_md,
)
from pa.skills.selection import select_procedure
from tests.integration import skill_support as support
from tests.integration.skill_support import OWNER_A, OWNER_B, SKILL, World, fixture_ctx, worker_ctx

world = support.world


def skill_md(
    name: str = "aisle-seats",
    description: str = "Use when the owner asks about seats on a flight",
    body: str = "Ask which seat the owner wants before searching.\nMention the stored preference.",
    extra: str = "",
) -> str:
    return f"---\nname: {name}\ndescription: {description}\n{extra}---\n{body}\n"


def write(registry: SkillRegistry, ctx: TrustedContext, text: str, **kwargs: Any):
    """`write_chat_skill` with the taint stated (it has no default), clean unless a test says."""
    kwargs.setdefault("tainted", False)
    return registry.write_chat_skill(ctx, text, **kwargs)


def refused(text: str, category: ErrorCategory) -> None:
    with pytest.raises(PaError) as caught:
        parse_chat_skill_md(text)
    assert caught.value.category is category


# --- validation: no capability, no tool ------------------------------------------------------


@pytest.mark.parametrize(
    "extra",
    [
        "capabilities: calendar_create_event\n",
        "required_capabilities: notify_owner\n",
        "capability: calendar_delete_event\n",
        "allowed-tools: web_search\n",
        "allowed_tools: web_search\n",
        "tools: calendar_move_event\n",
        "tool: shell\n",
        "permissions: all\n",
        "grants: everything\n",
        "Capabilities: notify_owner\n",
    ],
)
def test_a_capability_or_tool_grant_is_refused(extra: str) -> None:
    refused(skill_md(extra=extra), ErrorCategory.PERMISSION_DENIED)


@pytest.mark.parametrize(
    "extra",
    ["version: 2\n", "family: x\n", "preconditions: a=b\n", "name: second\n", "scope: chat\n"],
)
def test_any_other_key_is_refused_and_the_block_is_exactly_name_and_description(extra: str) -> None:
    refused(skill_md(extra=extra), ErrorCategory.INVALID_INPUT)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "no frontmatter\nname: x\n",
        "---\nname: x\ndescription: y\n",  # never closed
        "---\nname: x\n---\nbody\n",  # no description
        "---\nname: Bad Name\ndescription: y\n---\nbody\n",
        "---\nname: " + "a" * 49 + "\ndescription: y\n---\nbody\n",
        "---\nname: x\ndescription: y\n---\n\n",  # empty body
        "---\nname: x\ndescription: " + "d" * (MAX_CHAT_SKILL_DESCRIPTION + 1) + "\n---\nbody\n",
        "---\nname: x\ndescription: y\r\n---\nbody\n",
        "---\nname: x\ndescription: see https://example.test\n---\nbody\n",
        "---\nname: x\ndescription: y\n---\n```\nrm -rf\n```\n",
        "---\nname: x\ndescription: y\n---\n<script>x</script>\n",
        "---\nname: x\ndescription: y\n---\n[a link](https://example.test)\n",
        "---\nname: x\ndescription: y\n---\nbody with a \x07 bell\n",
        "---\nname: x\nnot a pair\ndescription: y\n---\nbody\n",
    ],
)
def test_malformed_or_non_text_skills_are_refused(text: str) -> None:
    refused(text, ErrorCategory.INVALID_INPUT)


def test_the_body_is_capped_at_about_800_tokens() -> None:
    # Grow a body word by word with the shared meter until one more word would pass the cap.
    fits = "word"
    while estimate_tokens(fits + " word") <= MAX_CHAT_SKILL_TOKENS:
        fits += " word"
    assert parse_chat_skill_md(skill_md(body=fits)).body == fits
    refused(skill_md(body=fits + " word"), ErrorCategory.INVALID_INPUT)
    # The meter is injectable: a stricter count refuses the same text.
    with pytest.raises(PaError):
        parse_chat_skill_md(skill_md(), count_tokens=lambda text: 801)


def test_the_name_and_description_are_read_back_as_written() -> None:
    parsed = parse_chat_skill_md(skill_md())
    assert (parsed.name, parsed.description) == (
        "aisle-seats",
        "Use when the owner asks about seats on a flight",
    )
    assert parsed.body.startswith("Ask which seat")


def test_a_skill_in_any_language_passes_because_only_structure_is_checked() -> None:
    body = "Vraag eerst welke stoel de eigenaar wil.\n座席を確認する。"
    assert parse_chat_skill_md(skill_md(description="Gebruik bij vluchten", body=body)).body == body


# --- the registry API, history, scope ---------------------------------------------------------


def test_a_chat_skill_is_created_updated_and_each_write_is_a_history_row(world: World) -> None:
    ctx = fixture_ctx(OWNER_A)
    created = write(world.registry, ctx, skill_md(), turn_id="turn_1")
    assert created.created is True and created.skill.version == 1
    assert created.skill.scope is SkillScope.CHAT

    again = write(world.registry, ctx, skill_md(), turn_id="turn_2")
    assert again.unchanged is True and again.skill.version == 1

    updated = write(
        world.registry, ctx, skill_md(body="Always offer the aisle first."), turn_id="turn_3"
    )
    assert updated.created is False and updated.skill.version == 2
    assert updated.skill.content_hash != created.skill.content_hash
    assert world.registry.get_chat_skill(ctx, "aisle-seats") == updated.skill

    first, second = world.registry.chat_skill_history(ctx)
    assert (first.op, first.version, first.before_body, first.turn_id) == (
        "create",
        1,
        None,
        "turn_1",
    )
    assert first.after_body is not None and first.after_body.startswith("Ask which seat")
    assert (second.op, second.version, second.turn_id) == ("update", 2, "turn_3")
    assert (
        second.before_body == first.after_body
        and second.after_body == "Always offer the aisle first."
    )
    assert (
        second.before_hash == first.after_hash and second.after_hash == updated.skill.content_hash
    )

    removed = world.registry.remove_chat_skill(ctx, "aisle-seats", turn_id="turn_4")
    assert removed.version == 2 and world.registry.chat_skills(ctx) == ()
    last = world.registry.chat_skill_history(ctx, "aisle-seats")[-1]
    assert (last.op, last.before_body, last.before_hash) == (
        "remove",
        None,
        updated.skill.content_hash,
    )
    assert all(
        h.before_body is None and h.after_body is None
        for h in world.registry.chat_skill_history(ctx, "aisle-seats")
    )  # older rows of the removed skill are scrubbed too


def test_a_refused_write_leaves_no_row_and_no_history(world: World) -> None:
    ctx = fixture_ctx(OWNER_A)
    with pytest.raises(PaError):
        write(world.registry, ctx, skill_md(extra="capabilities: notify_owner\n"), turn_id="t")
    assert world.registry.chat_skills(ctx) == ()
    assert world.registry.chat_skill_history(ctx) == ()


def test_only_the_owners_channel_writes_a_chat_skill(world: World) -> None:
    with pytest.raises(PaError) as caught:
        write(world.registry, worker_ctx(OWNER_A), skill_md(), turn_id="t")
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert world.registry.chat_skills(fixture_ctx(OWNER_A)) == ()


def test_one_owners_chat_skills_are_not_anothers(world: World) -> None:
    write(world.registry, fixture_ctx(OWNER_A), skill_md(), turn_id="t")
    assert world.registry.chat_skills(fixture_ctx(OWNER_B)) == ()
    assert world.registry.get_chat_skill(fixture_ctx(OWNER_B), "aisle-seats") is None
    with pytest.raises(PaError):
        world.registry.remove_chat_skill(fixture_ctx(OWNER_B), "aisle-seats", turn_id="t")
    # B may use the same name for their own.
    assert write(world.registry, fixture_ctx(OWNER_B), skill_md(), turn_id="t").created


def test_the_number_of_chat_skills_is_bounded(world: World) -> None:
    ctx = fixture_ctx(OWNER_A)
    for i in range(MAX_CHAT_SKILLS):
        write(world.registry, ctx, skill_md(name=f"skill-{i}"), turn_id="t")
    with pytest.raises(PaError) as caught:
        write(world.registry, ctx, skill_md(name="one-too-many"), turn_id="t")
    assert caught.value.category is ErrorCategory.BUDGET_EXHAUSTED
    # Updating one that exists is still allowed at the cap.
    assert (
        write(
            world.registry, ctx, skill_md(name="skill-0", body="changed"), turn_id="t"
        ).skill.version
        == 2
    )


def test_the_two_scopes_never_share_a_name(world: World) -> None:
    ctx = fixture_ctx(OWNER_A)
    world.enable(OWNER_A)
    world.install(OWNER_A)  # a procedure skill called SKILL
    with pytest.raises(PaError) as caught:
        write(world.registry, ctx, skill_md(name=SKILL), turn_id="t")
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    write(world.registry, ctx, skill_md(), turn_id="t")
    assert world.registry.scope_of(ctx, SKILL) is SkillScope.PROCEDURE
    assert world.registry.scope_of(ctx, "aisle-seats") is SkillScope.CHAT
    assert world.registry.scope_of(ctx, "nothing-by-that-name") is None


# --- excluded from intake selection, pins and the catalog ---------------------------------------


def snapshot(world: World):
    ctx = fixture_ctx(OWNER_A)
    with world.store.db.reader() as conn:
        rows = {
            table: [tuple(r) for r in conn.execute(f"SELECT * FROM {table} ORDER BY 1, 2")]  # noqa: S608  # fixed names
            for table in (
                "skill_versions",
                "skill_pointers",
                "skill_catalog_heads",
                "skill_activation_audit",
                "episode_skill_pins",
                "skill_version_support",
                "skill_validation_reports",
            )
        }
    return (
        rows,
        world.registry.catalog_revision(ctx),
        world.registry.active(ctx),
        world.registry.audit(ctx),
    )


def test_a_chat_skill_is_absent_from_the_catalog_the_pins_and_the_audit(world: World) -> None:
    ctx = fixture_ctx(OWNER_A)
    world.enable(OWNER_A)
    world.install(OWNER_A)
    episode = world.episode(OWNER_A, "before")
    lines_before = world.registry.catalog_lines(ctx, episode)  # this pins the episode
    before = snapshot(world)

    for i in range(3):
        write(world.registry, ctx, skill_md(name=f"chat-{i}"), turn_id=f"t{i}")
    write(world.registry, ctx, skill_md(name="chat-0", body="newer text"), turn_id="t9")
    world.registry.remove_chat_skill(ctx, "chat-1", turn_id="t10")

    assert snapshot(world) == before  # not one catalog row, revision or audit entry moved
    assert world.registry.catalog_lines(ctx, episode) == lines_before
    later = world.episode(OWNER_A, "after")
    names = {v.manifest.name for v in world.registry.episode_skills(ctx, later).versions}
    assert names == {SKILL}
    assert {p.name for p in world.registry.pin_episode(ctx, later)} == {SKILL}
    assert all("chat-" not in line for line in world.registry.catalog_lines(ctx, later))


def test_intake_selection_never_chooses_a_chat_skill(world: World) -> None:
    ctx = fixture_ctx(OWNER_A)
    world.enable(OWNER_A)
    # A chat skill whose words would match any obligation, and no procedure skill at all.
    write(
        world.registry,
        ctx,
        skill_md(name="deadline", description="Use for every deadline task", body="Deadline."),
        turn_id="t",
    )
    obligation = world.obligation(OWNER_A, kind=ObligationKind.DEADLINE)
    episode = world.episode(OWNER_A, "select")
    choice = select_procedure(world.registry, ctx, episode, obligation)
    assert choice.name is None and choice.version is None
    # With a procedure skill installed, only it can be chosen.
    world.install(OWNER_A)
    later = world.episode(OWNER_A, "select2")
    chosen = select_procedure(world.registry, ctx, later, obligation)
    assert chosen.name in (SKILL, None)
    assert chosen.name != "deadline"


def test_a_chat_skill_has_no_capability_column_anywhere_to_hold_one(world: World) -> None:
    with world.store.db.reader() as conn:
        columns = {r["name"] for r in conn.execute("PRAGMA table_info(chat_skills)")}
    assert columns == {
        "owner_id",
        "name",
        "description",
        "body",
        "version",
        "content_hash",
        "turn_id",
        "created_at",
        "updated_at",
        "skill_id",
        "written_in_tainted_turn",
        "disabled_at",  # D11.7g: the owner's off switch, a timestamp and nothing that grants
    }


# --- fix round: taint, sources and erasure, bounded history, name shadowing -------------------


def event_ref(world: World, key: str = "chat_src") -> str:
    ref = world.event(OWNER_A, key)
    return f"event:{ref.source_event_id}"


def test_a_chat_skill_remembers_that_it_was_written_in_a_tainted_turn(world: World) -> None:
    ctx = fixture_ctx(OWNER_A)
    clean = write(world.registry, ctx, skill_md(name="clean-one"), turn_id="t1")
    dirty = write(world.registry, ctx, skill_md(name="dirty-one"), turn_id="t2", tainted=True)
    assert clean.skill.written_in_tainted_turn is False
    assert dirty.skill.written_in_tainted_turn is True
    stored = {s.name: s.written_in_tainted_turn for s in world.registry.chat_skills(ctx)}
    assert stored == {"clean-one": False, "dirty-one": True}
    index = world.registry.chat_skill_index(ctx)
    assert index.any_tainted is True
    assert index.lines == (
        "clean-one: Use when the owner asks about seats on a flight",
        "dirty-one: Use when the owner asks about seats on a flight",
    )


def test_the_taint_follows_the_latest_text_and_an_unchanged_write_does_not_clear_it(
    world: World,
) -> None:
    ctx = fixture_ctx(OWNER_A)
    write(world.registry, ctx, skill_md(), turn_id="t1", tainted=True)
    same = write(world.registry, ctx, skill_md(), turn_id="t2", tainted=False)
    assert same.unchanged and same.skill.written_in_tainted_turn is True  # nothing was rewritten
    rewritten = write(
        world.registry, ctx, skill_md(body="Written by the owner now."), turn_id="t3", tainted=False
    )
    assert rewritten.skill.written_in_tainted_turn is False
    assert world.registry.chat_skill_index(ctx).any_tainted is False


def test_the_taint_must_be_stated(world: World) -> None:
    with pytest.raises(TypeError):
        world.registry.write_chat_skill(fixture_ctx(OWNER_A), skill_md(), turn_id="t")  # type: ignore[call-arg]  # the missing argument is the point


def test_erasing_the_message_a_chat_skill_was_written_from_deletes_it_and_scrubs_its_history(
    world: World,
) -> None:
    ctx = fixture_ctx(OWNER_A)
    ref = event_ref(world)
    write(
        world.registry, ctx, skill_md(name="from-a-message", body="Sourceword procedure."),
        turn_id="t1", derived_from=(ref,),
    )  # fmt: skip
    write(
        world.registry, ctx, skill_md(name="from-a-message", body="Sourceword procedure, v2."),
        turn_id="t2", derived_from=(ref,),
    )  # fmt: skip
    keep = write(world.registry, ctx, skill_md(name="unrelated"), turn_id="t3").skill
    assert any("Sourceword" in (h.after_body or "") for h in world.registry.chat_skill_history(ctx))

    with world.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE source_events SET retention = 'erased' WHERE event_id = ?",
            (ref.removeprefix("event:"),),
        )

    assert [s.name for s in world.registry.chat_skills(ctx)] == ["unrelated"]
    history = world.registry.chat_skill_history(ctx, "from-a-message")
    assert [h.op for h in history] == ["create", "update", "erase"]
    assert all(
        h.before_body is None and h.after_body is None and h.before_description is None
        for h in history
    )
    assert world.registry.get_chat_skill(ctx, "unrelated") == keep
    with world.store.db.reader() as conn:
        assert conn.execute("SELECT COUNT(*) FROM chat_skill_derivations").fetchone()[0] == 0


def test_erasing_the_source_of_a_removed_chat_skill_scrubs_the_text_its_history_kept(
    world: World,
) -> None:
    ctx = fixture_ctx(OWNER_A)
    ref = event_ref(world)
    write(
        world.registry, ctx, skill_md(name="short-lived", body="Removedword procedure."),
        turn_id="t1", derived_from=(ref,),
    )  # fmt: skip
    world.registry.remove_chat_skill(ctx, "short-lived", turn_id="t2")
    assert world.registry.chat_skill_history(ctx)[-1].before_body is None  # scrubbed at removal

    with world.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO source_events (event_id, owner_id, connection_id, connection_generation,"
            " provider_id, revision, revision_authority, event_kind, provider_principal,"
            " resource_id, anchor_json, observed_at, content_hash, retention)"
            " SELECT 'evt_later', owner_id, connection_id, connection_generation, 'later', '1',"
            " revision_authority, event_kind, provider_principal, resource_id, anchor_json,"
            " observed_at, content_hash, retention FROM source_events WHERE event_id = ?",
            (ref.removeprefix("event:"),),
        )
        conn.execute(
            "INSERT INTO source_retractions (owner_id, event_id, retracted_by_event_id,"
            " retracted_at) SELECT owner_id, event_id, 'evt_later', observed_at"
            " FROM source_events WHERE event_id = ?",
            (ref.removeprefix("event:"),),
        )

    with world.store.db.reader() as conn:
        blob = " ".join(str(tuple(r)) for r in conn.execute("SELECT * FROM chat_skill_history"))
    assert "Removedword" not in blob
    assert world.registry.chat_skills(ctx) == ()


def test_a_chat_skill_source_must_be_an_event_of_this_owner_that_still_exists(
    world: World,
) -> None:
    ctx = fixture_ctx(OWNER_A)
    other = world.event(OWNER_B, "foreign")
    for bad, category in (
        ("fact:abc", ErrorCategory.INVALID_INPUT),
        ("event:", ErrorCategory.INVALID_INPUT),
        ("event:evt_missing", ErrorCategory.SOURCE_UNAVAILABLE),
        (f"event:{other.source_event_id}", ErrorCategory.SOURCE_UNAVAILABLE),
    ):
        with pytest.raises(PaError) as caught:
            write(world.registry, ctx, skill_md(), turn_id="t", derived_from=(bad,))
        assert caught.value.category is category, bad
    too_many = tuple(f"event:evt_{i}" for i in range(6))
    with pytest.raises(PaError):
        write(world.registry, ctx, skill_md(), turn_id="t", derived_from=too_many)
    assert world.registry.chat_skills(ctx) == ()


def test_a_skill_removed_and_written_again_is_a_new_skill_with_its_own_sources(
    world: World,
) -> None:
    ctx = fixture_ctx(OWNER_A)
    ref = event_ref(world)
    old = write(world.registry, ctx, skill_md(), turn_id="t1", derived_from=(ref,)).skill
    world.registry.remove_chat_skill(ctx, "aisle-seats", turn_id="t2")
    new = write(world.registry, ctx, skill_md(), turn_id="t3").skill  # no source this time
    assert new.skill_id != old.skill_id
    with world.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE source_events SET retention = 'erased' WHERE event_id = ?",
            (ref.removeprefix("event:"),),
        )
    # The erased message belonged to the first skill; the second one, a different life, stays.
    assert [s.skill_id for s in world.registry.chat_skills(ctx)] == [new.skill_id]


def test_chat_skill_history_is_bounded_per_skill_and_per_owner(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = fixture_ctx(OWNER_A)
    for i in range(CHAT_HISTORY_PER_SKILL + 5):
        write(world.registry, ctx, skill_md(body=f"Body number {i}."), turn_id=f"t{i}")
    history = world.registry.chat_skill_history(ctx, "aisle-seats")
    assert len(history) == CHAT_HISTORY_PER_SKILL
    assert history[-1].after_body == f"Body number {CHAT_HISTORY_PER_SKILL + 4}."
    with world.store.db.reader() as conn:
        blob = " ".join(str(tuple(r)) for r in conn.execute("SELECT * FROM chat_skill_history"))
    assert "Body number 0." not in blob

    import pa.skills.registry as registry_module

    monkeypatch.setattr(registry_module, "CHAT_HISTORY_PER_OWNER", 4)
    world.registry.remove_chat_skill(ctx, "aisle-seats", turn_id="tz")
    assert len(world.registry.chat_skill_history(ctx)) == 4


def test_a_procedure_skill_cannot_take_the_name_of_a_chat_skill(world: World) -> None:
    ctx = fixture_ctx(OWNER_A)
    world.enable(OWNER_A)
    write(world.registry, ctx, skill_md(name=SKILL), turn_id="t")
    with pytest.raises(PaError) as caught:
        world.add_version(OWNER_A, name=SKILL)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert "chat skill" in caught.value.failure.message
    assert world.registry.scope_of(ctx, SKILL) is SkillScope.CHAT


def test_the_token_counter_is_injectable_for_a_write(world: World) -> None:
    ctx = fixture_ctx(OWNER_A)
    with pytest.raises(PaError):
        write(world.registry, ctx, skill_md(), turn_id="t", count_tokens=lambda text: 801)
    assert write(world.registry, ctx, skill_md(), turn_id="t", count_tokens=lambda text: 1).created

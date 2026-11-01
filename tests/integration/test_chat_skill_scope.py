"""S0b acceptance (AD-30 5.1): the `chat` skill scope — text only, no capability, history on every
write, and invisible to intake selection, episode pins and the procedure catalog."""

from __future__ import annotations

import pytest

from pa.core.models import ObligationKind
from pa.core.results import ErrorCategory, PaError
from pa.skills.registry import (
    MAX_CHAT_SKILL_DESCRIPTION,
    MAX_CHAT_SKILL_TOKENS,
    MAX_CHAT_SKILLS,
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
    fits = "w" * (MAX_CHAT_SKILL_TOKENS * 3)
    assert parse_chat_skill_md(skill_md(body=fits)).body == fits
    refused(skill_md(body=fits + "w"), ErrorCategory.INVALID_INPUT)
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
    created = world.registry.write_chat_skill(ctx, skill_md(), turn_id="turn_1")
    assert created.created is True and created.skill.version == 1
    assert created.skill.scope is SkillScope.CHAT

    again = world.registry.write_chat_skill(ctx, skill_md(), turn_id="turn_2")
    assert again.unchanged is True and again.skill.version == 1

    updated = world.registry.write_chat_skill(
        ctx, skill_md(body="Always offer the aisle first."), turn_id="turn_3"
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
    assert (last.op, last.before_body) == ("remove", "Always offer the aisle first.")


def test_a_refused_write_leaves_no_row_and_no_history(world: World) -> None:
    ctx = fixture_ctx(OWNER_A)
    with pytest.raises(PaError):
        world.registry.write_chat_skill(
            ctx, skill_md(extra="capabilities: notify_owner\n"), turn_id="t"
        )
    assert world.registry.chat_skills(ctx) == ()
    assert world.registry.chat_skill_history(ctx) == ()


def test_only_the_owners_channel_writes_a_chat_skill(world: World) -> None:
    with pytest.raises(PaError) as caught:
        world.registry.write_chat_skill(worker_ctx(OWNER_A), skill_md(), turn_id="t")
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert world.registry.chat_skills(fixture_ctx(OWNER_A)) == ()


def test_one_owners_chat_skills_are_not_anothers(world: World) -> None:
    world.registry.write_chat_skill(fixture_ctx(OWNER_A), skill_md(), turn_id="t")
    assert world.registry.chat_skills(fixture_ctx(OWNER_B)) == ()
    assert world.registry.get_chat_skill(fixture_ctx(OWNER_B), "aisle-seats") is None
    with pytest.raises(PaError):
        world.registry.remove_chat_skill(fixture_ctx(OWNER_B), "aisle-seats", turn_id="t")
    # B may use the same name for their own.
    assert world.registry.write_chat_skill(fixture_ctx(OWNER_B), skill_md(), turn_id="t").created


def test_the_number_of_chat_skills_is_bounded(world: World) -> None:
    ctx = fixture_ctx(OWNER_A)
    for i in range(MAX_CHAT_SKILLS):
        world.registry.write_chat_skill(ctx, skill_md(name=f"skill-{i}"), turn_id="t")
    with pytest.raises(PaError) as caught:
        world.registry.write_chat_skill(ctx, skill_md(name="one-too-many"), turn_id="t")
    assert caught.value.category is ErrorCategory.BUDGET_EXHAUSTED
    # Updating one that exists is still allowed at the cap.
    assert (
        world.registry.write_chat_skill(
            ctx, skill_md(name="skill-0", body="changed"), turn_id="t"
        ).skill.version
        == 2
    )


def test_the_two_scopes_never_share_a_name(world: World) -> None:
    ctx = fixture_ctx(OWNER_A)
    world.enable(OWNER_A)
    world.install(OWNER_A)  # a procedure skill called SKILL
    with pytest.raises(PaError) as caught:
        world.registry.write_chat_skill(ctx, skill_md(name=SKILL), turn_id="t")
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    world.registry.write_chat_skill(ctx, skill_md(), turn_id="t")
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
        world.registry.write_chat_skill(ctx, skill_md(name=f"chat-{i}"), turn_id=f"t{i}")
    world.registry.write_chat_skill(ctx, skill_md(name="chat-0", body="newer text"), turn_id="t9")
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
    world.registry.write_chat_skill(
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
    }

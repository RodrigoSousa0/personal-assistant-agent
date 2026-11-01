"""D5.7 part 2, acceptance 11 and the parity rule: `/sites` works the same from the Telegram chat,
the `john` session, `john sites` and (for the options only the command line has) `pa sources`.

One command service holds the rules, so the proposal text, the refusals and the confirmation are
compared across the channels, with the random confirmation code masked. Every site is synthetic and
nothing is fetched.
"""

from __future__ import annotations

import contextlib
import io
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

from pa.app import main
from pa.cli.local_channel import ReplyKind
from pa.cli.program import ProgramSeams
from tests.integration.d6_support import OWNER, count, rows
from tests.integration.test_command_parity import Rig, build, john, telegram_says
from tests.integration.test_john_cli_session import Script

URL = "https://docs.example.org/docs"
HOST = "docs.example.org"
CODE = re.compile(r"\b[A-Z2-9]{4}-[A-Z2-9]{4}\b")


def masked(text: str) -> str:
    return CODE.sub("CODE", text)


def sites_of(rig: Rig) -> list[str]:
    return [r["host"] for r in rows(rig.w.store, "SELECT host FROM web_sites ORDER BY host")]


@pytest.fixture
def pair(tmp_path: Path) -> Iterator[tuple[Rig, Rig]]:
    rigs = (build(tmp_path, "chat"), build(tmp_path, "cli"))
    yield rigs
    for rig in rigs:
        rig.w.store.close()


# --- the same words and the same state in the chat and the command service ----------------------


def test_the_proposal_and_the_confirmation_are_the_same_in_the_chat_and_the_command_service(
    pair: tuple[Rig, Rig],
) -> None:
    chat, cli = pair
    said, refused = telegram_says(chat, f"/sites add {URL} /api")
    local = cli.local.run(f"/sites add {URL} /api")

    assert not refused and local.category is None and local.kind is ReplyKind.SITES
    assert masked(said) == masked(local.text)
    assert local.confirm_code is not None and sites_of(cli) == [] and sites_of(chat) == []

    chat_code = CODE.search(said)
    assert chat_code is not None
    done, _ = telegram_says(chat, f"/sites confirm {chat_code.group(0)}")
    again = cli.local.run(f"/sites confirm {local.confirm_code}")
    assert done == again.text and done.startswith(f"Registered {HOST}")
    assert sites_of(chat) == sites_of(cli) == [HOST]


@pytest.mark.parametrize(
    "line",
    [
        "/sites add http://docs.example.org/",
        "/sites add https://127.0.0.1/",
        "/sites add https://user:pw@docs.example.org/",  # pragma: allowlist secret
        "/sites remove nothing.example.org",
        "/sites confirm ZZZZ-ZZZZ",
        "/sites refresh",
    ],
)
def test_a_refusal_has_the_same_sentence_and_a_typed_category_in_both(
    pair: tuple[Rig, Rig], line: str
) -> None:
    chat, cli = pair
    said, refused = telegram_says(chat, line)
    local = cli.local.run(line)

    assert refused and local.category is not None
    assert said == local.text and "pw" not in said and "127.0.0.1" not in said


@pytest.mark.parametrize("line", ["/sites add", "/sites remove", "/sites confirm"])
def test_an_incomplete_command_gets_the_same_guidance_in_both(
    pair: tuple[Rig, Rig], line: str
) -> None:
    chat, cli = pair
    said, refused = telegram_says(chat, line)
    local = cli.local.run(line)

    assert not refused and local.category is None and said == local.text


def test_a_code_from_the_chat_does_not_confirm_in_the_command_service(
    pair: tuple[Rig, Rig],
) -> None:
    chat, cli = pair
    said, _ = telegram_says(chat, f"/sites add {URL}")
    code = CODE.search(said)
    assert code is not None

    assert cli.local.run(f"/sites confirm {code.group(0)}").category == "permission_denied"
    assert sites_of(cli) == []


# --- john sites ---------------------------------------------------------------------------------


def test_john_sites_add_with_yes_proposes_then_confirms_with_the_same_validation(
    pair: tuple[Rig, Rig], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, cli = pair
    code, out = john(cli, tmp_path, monkeypatch, "sites", "add", URL, "--paths", "/api", "--yes")

    assert code == 0, out
    assert "Register this trusted site?" in out and "/docs, /api" in out
    assert "/sites confirm" not in out  # the session asks instead of showing the chat's code
    assert f"Registered {HOST}" in out
    assert sites_of(cli) == [HOST]
    assert "http" not in re.sub(r"https://", "", out)


def test_john_sites_without_yes_and_without_a_terminal_changes_nothing(
    pair: tuple[Rig, Rig], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, cli = pair
    code, out = john(cli, tmp_path, monkeypatch, "sites", "add", URL)

    assert code == 1 and sites_of(cli) == [] and "yes or no" in out


def test_john_sites_add_asks_and_a_no_adds_nothing_a_yes_adds_it(
    pair: tuple[Rig, Rig], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, cli = pair
    _, out = john(cli, tmp_path, monkeypatch, lines=(f"/sites add {URL}", "n", "/quit"))
    assert "Nothing was changed." in out and sites_of(cli) == []

    _, out = john(cli, tmp_path, monkeypatch, lines=(f"/sites add {URL}", "y", "/quit"))
    assert f"Registered {HOST}" in out and sites_of(cli) == [HOST]


def test_john_sites_lists_refreshes_and_removes(
    pair: tuple[Rig, Rig], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, cli = pair
    john(cli, tmp_path, monkeypatch, "sites", "add", URL, "--yes")

    code, out = john(cli, tmp_path, monkeypatch, "sites")
    assert code == 0 and f"{HOST}: 0 pages, 0 chunks" in out

    code, out = john(cli, tmp_path, monkeypatch, "sites", "remove", HOST.upper(), "--yes")
    assert code == 0 and f"Removed {HOST}" in out and sites_of(cli) == []

    code, out = john(cli, tmp_path, monkeypatch, "sites", "refresh")
    assert code == 1  # nothing is registered
    assert "nothing to refresh" in out


def test_john_sites_cannot_allow_plain_http(
    pair: tuple[Rig, Rig], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, cli = pair
    code, out = john(
        cli, tmp_path, monkeypatch, "sites", "add", "http://docs.example.org/", "--yes"
    )

    assert code == 1 and sites_of(cli) == [] and "command line" in out


def test_a_confirmation_line_is_not_kept_in_the_session_history() -> None:
    from pa.cli.session import history_allowed

    assert history_allowed("/sites add https://docs.example.org/")
    assert not history_allowed("/sites confirm ABCD-EFGH")


# --- john sites with options (--every, --allow-http) ---------------------------------------------


def prog(
    rig: Rig,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    *argv: str,
    lines: tuple[str, ...] = (),
    tty: bool = False,
) -> tuple[int, str]:
    monkeypatch.setenv("PA_MODE", "personal")
    monkeypatch.setenv("PA_DATA_DIR", str(rig.db.parent))
    monkeypatch.setenv("PA_RUN_OWNER", OWNER)
    out = io.StringIO()
    seams = ProgramSeams(
        stdout=out,
        env={"NO_COLOR": "1", "JOHN_CMD_PREFIX": ""},
        read=Script(*lines),
        stdin_tty=lambda: tty,
        secrets=rig.secrets,  # pyright: ignore[reportArgumentType] - a SecretStore
        history=False,
        clock=rig.w.clock,
    )
    with contextlib.redirect_stdout(out):
        code = main(list(argv), prog=name, seams=seams)
    return code, out.getvalue()


def test_john_sites_add_with_options_list_and_remove(
    pair: tuple[Rig, Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, cli = pair
    code, out = prog(
        cli,
        monkeypatch,
        "john",
        "sites",
        "add",
        URL,
        "--paths",
        "/api",
        "--every",
        "12",
        "--yes",
    )
    assert code == 0, out
    assert f"Registered {HOST}" in out and "Refreshed every 12 h" in out
    assert "/sites confirm" not in out

    code, out = prog(cli, monkeypatch, "john", "sites", "list")
    assert code == 0 and f"{HOST}: 0 pages" in out and "every 12 h" in out

    code, out = prog(cli, monkeypatch, "john", "sites", "remove", HOST, "--yes")
    assert code == 0 and f"Removed {HOST}" in out and sites_of(cli) == []


def test_john_sites_list_is_john_sites(
    pair: tuple[Rig, Rig], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, cli = pair
    assert john(cli, tmp_path, monkeypatch, "sites", "list") == john(
        cli, tmp_path, monkeypatch, "sites"
    )


def test_options_ask_and_without_a_terminal_or_yes_change_nothing(
    pair: tuple[Rig, Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, cli = pair
    code, out = prog(cli, monkeypatch, "john", "sites", "add", URL, "--every", "6")
    assert code == 1 and "no terminal" in out.lower() and sites_of(cli) == []

    args = ("sites", "add", URL, "--every", "6")
    code, out = prog(cli, monkeypatch, "john", *args, lines=("n",), tty=True)
    assert code == 0 and "Nothing was changed." in out and sites_of(cli) == []

    code, out = prog(cli, monkeypatch, "john", *args, lines=("yes",), tty=True)
    assert code == 0 and sites_of(cli) == [HOST]


def test_allow_http_exists_on_the_command_line_only(
    pair: tuple[Rig, Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    chat, cli = pair
    code, out = prog(cli, monkeypatch, "john", "sites", "add", "http://docs.example.org/", "--yes")
    assert code == 1 and "Plain http needs --allow-http on the command line" in " ".join(
        out.split()
    )
    assert sites_of(cli) == []

    args = ("sites", "add", "http://docs.example.org/", "--allow-http", "--yes")
    code, out = prog(cli, monkeypatch, "john", *args)
    assert code == 0 and "Plain http" in out and sites_of(cli) == [HOST]
    # The chat has no such option, and a plain-http address is refused there.
    _, refused = telegram_says(chat, "/sites add http://docs.example.org/")
    assert refused and sites_of(chat) == []
    assert count(chat.w.store, "web_sites") == 0


def test_the_options_belong_to_adding_a_site(
    pair: tuple[Rig, Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, cli = pair
    for argv in (("sites", "--every", "6"), ("sites", "remove", HOST, "--allow-http")):
        code, out = prog(cli, monkeypatch, "john", *argv)
        assert code == 2 and "john sites add <address> --every 12" in out
    assert sites_of(cli) == []


def test_without_a_database_it_says_so_in_john_words(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PA_MODE", "personal")
    monkeypatch.setenv("PA_DATA_DIR", str(tmp_path / "nothing_here"))
    monkeypatch.setenv("PA_RUN_OWNER", OWNER)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = main(
            ["sites", "add", URL, "--every", "6"],
            prog="john",
            seams=ProgramSeams(history=False, secrets=None, stdin_tty=lambda: False),
        )
    assert code == 1 and "run `john onboard` first" in out.getvalue()


def test_pa_sources_is_a_silent_alias_the_owner_never_sees(
    pair: tuple[Rig, Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, cli = pair
    code, out = prog(cli, monkeypatch, "pa", "sources", "add-site", URL, "--yes")
    assert code == 0 and sites_of(cli) == [HOST]
    code, out = prog(cli, monkeypatch, "pa", "sources", "list-sites")
    assert code == 0 and HOST in out
    for name in ("pa", "john"):
        with pytest.raises(SystemExit):
            prog(cli, monkeypatch, name, "--help")
    code, out = prog(cli, monkeypatch, "john", "sites", "remove", HOST, "--yes")
    assert code == 0 and sites_of(cli) == []


def test_no_owner_facing_text_names_pa_or_uv(
    pair: tuple[Rig, Rig], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rodrigo's rule: every command the owner is shown is a `john` command."""
    _, cli = pair
    seen = [
        john(cli, tmp_path, monkeypatch, "sites", "add", URL, "--yes")[1],
        john(cli, tmp_path, monkeypatch, "sites")[1],
        john(cli, tmp_path, monkeypatch, "sites", "add", "http://x.example.org", "--yes")[1],
        john(cli, tmp_path, monkeypatch, "sites", "refresh")[1],
        john(cli, tmp_path, monkeypatch, "help", "sites")[1],
        cli.local.run("/sites add").text,
        cli.local.run("/sites remove").text,
        cli.local.run("/sites confirm").text,
        cli.local.run("/sites").text,
    ]
    for text in seen:
        assert "uv run" not in text and "pa sources" not in text and "`pa " not in text, text

"""The John AI log file: content-free by construction, masked as a second layer, rotated safely
(comparison item 8, acceptance 5).
"""

from __future__ import annotations

import logging
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from pa.ops.logging import (
    MASK,
    SafeRotatingFileHandler,
    configure_logging,
    log_activity,
    log_path,
    mask_secrets,
    parse_activity_line,
    read_activity,
)

TOKEN = "123456789:" + "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"  # pragma: allowlist secret
BODY = "Synthetic message body about the school pickup on Thursday"
TITLE = "Synthetic task title: renew the library card"


@pytest.fixture
def pa_logger() -> logging.Logger:
    """A private logger tree so a test never touches the real `pa` loggers."""
    logger = logging.getLogger("pa_test_" + str(id(object())))
    logger.propagate = False
    return logger


def test_a_token_and_a_bot_url_never_reach_the_file(
    tmp_path: Path, pa_logger: logging.Logger
) -> None:
    with configure_logging(tmp_path, logger=pa_logger):
        pa_logger.warning("calling https://api.telegram.org/bot%s/getMe now", TOKEN)
        pa_logger.error("token=%s and bearer abcdefghijkl", TOKEN)
        pa_logger.info("plain %s", TOKEN)
    text = log_path(tmp_path).read_text(encoding="utf-8")
    assert TOKEN not in text and "AbCdEfGhIjKl" not in text and "abcdefghijkl" not in text
    assert MASK in text and "/bot" + MASK + "/getMe" in text


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_the_log_folder_and_file_are_owner_only(tmp_path: Path, pa_logger: logging.Logger) -> None:
    (tmp_path / "logs").mkdir(mode=0o755)  # an older, wider folder is narrowed too
    with configure_logging(tmp_path, logger=pa_logger):
        pa_logger.info("hello")
    assert oct((tmp_path / "logs").stat().st_mode & 0o777) == "0o700"
    assert oct(log_path(tmp_path).stat().st_mode & 0o777) == "0o600"


def test_mask_secrets_leaves_ordinary_text_alone() -> None:
    assert (
        mask_secrets("sync finished: 3 items at 12:34:56") == "sync finished: 3 items at 12:34:56"
    )
    assert mask_secrets(f"x {TOKEN} y") == f"x {MASK} y"


def test_activity_lines_carry_ids_and_counts_but_no_free_text(tmp_path: Path) -> None:
    with configure_logging(tmp_path, logger=logging.getLogger("pa.activity")):
        log_activity("sync", "synced", ref="con_gmail", count=3, source="gmail")
        log_activity(BODY, "synced")  # an area that is not a short code
        log_activity("sync", TITLE, ref=BODY, count=-1, source=TITLE)
    text = log_path(tmp_path).read_text(encoding="utf-8")
    assert BODY not in text and TITLE not in text and "school pickup" not in text
    records = list(read_activity(log_path(tmp_path)))
    assert (records[0].area, records[0].code, records[0].ref) == ("sync", "synced", "con_gmail")
    assert (records[0].count, records[0].source) == (3, "gmail")
    assert [r.area for r in records[1:]] == ["other", "sync"]  # offered text became "other"


def test_an_exception_is_logged_as_its_class_name_only(
    tmp_path: Path, pa_logger: logging.Logger
) -> None:
    with configure_logging(tmp_path, logger=pa_logger):
        try:
            raise ValueError(BODY)
        except ValueError:
            pa_logger.exception("poll failed")
    text = log_path(tmp_path).read_text(encoding="utf-8")
    assert "exception=ValueError" in text and BODY not in text and "Traceback" not in text


def test_lines_are_utc_iso_level_logger_message(tmp_path: Path, pa_logger: logging.Logger) -> None:
    with configure_logging(tmp_path, logger=pa_logger):
        pa_logger.warning("owner channel stopped (permission_denied)")
    (line,) = log_path(tmp_path).read_text(encoding="utf-8").splitlines()
    stamp, level, name, *message = line.split(" ")
    datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    assert (level, name) == ("WARNING", pa_logger.name)
    assert " ".join(message) == "owner channel stopped (permission_denied)"


def test_the_activity_line_round_trips_and_other_lines_are_skipped() -> None:
    line = (
        "2026-10-28T13:32:00Z INFO pa.activity area=job code=finished ref=job_8c1f2a n=2 src=gmail"
    )
    record = parse_activity_line(line)
    assert record is not None and (record.area, record.code, record.ref) == (
        "job",
        "finished",
        "job_8c1f2a",
    )
    for other in (
        "2026-10-28T13:32:00Z WARNING pa.ops.runtime owner channel stopped",
        "2026-10-28T13:32:00Z INFO pa.activity area=job code=finished ref=Bad Ref",
        "garbage",
        "2026-13-45T99:99:99Z INFO pa.activity area=a code=b",
    ):
        assert parse_activity_line(other) is None


def test_rollover_with_the_file_open_elsewhere_does_not_raise(tmp_path: Path) -> None:
    """On Windows a log file another process holds open cannot be renamed."""

    class Locked(SafeRotatingFileHandler):
        def rotate(self, source: str, dest: str) -> None:
            raise PermissionError("in use")

    path = tmp_path / "john.log"
    handler = Locked(path, maxBytes=50, backupCount=1, encoding="utf-8")
    logger = logging.getLogger("locked_test")
    logger.propagate = False
    logger.addHandler(handler)
    try:
        for index in range(10):
            logger.warning("line number %d with some padding to pass the size", index)
    finally:
        logger.removeHandler(handler)
        handler.close()
    assert path.read_text(encoding="utf-8").count("line number") >= 1


def test_the_queue_does_not_block_and_stop_flushes(
    tmp_path: Path, pa_logger: logging.Logger
) -> None:
    handle = configure_logging(tmp_path, logger=pa_logger)
    for index in range(200):
        pa_logger.info("entry %d", index)
    handle.stop()
    assert log_path(tmp_path).read_text(encoding="utf-8").count("entry ") == 200
    assert log_path(tmp_path).parent.name == "logs"


def test_a_bare_provider_key_is_masked_without_a_label() -> None:
    """AD-34: a library may log a header value on its own, with no `api_key=` in front of it."""
    key = "sk-ant-" + "api03-" + "x" * 40  # built here: a key-shaped string, not a credential
    masked = mask_secrets(f"request failed for {key} after 1 attempt")
    assert key not in masked
    assert "x" * 12 not in masked
    assert masked.startswith("request failed for ") and masked.endswith(" after 1 attempt")
    assert mask_secrets("the task-ant-farm note") == "the task-ant-farm note"


# Key-shaped strings are assembled here, so no literal in this file looks like a credential.
_FILL = "".join(chr(ord("a") + index % 26) for index in range(24))  # letters a to x
_SHAPES = {
    "google access": "ya29." + _FILL + _FILL,
    "google refresh": "1//" + _FILL + _FILL,
    "google client": "GOCSPX-" + _FILL,
    "google authorisation code": "4/0A" + _FILL,
    "web search": "tvly-" + _FILL,
}


@pytest.mark.parametrize("name", sorted(_SHAPES))
def test_a_bare_credential_of_each_shape_in_use_is_masked(name: str) -> None:
    """16 November review: only the Telegram token and the hosted key were masked on their own.
    An exception text or a library line can carry any of the others without a label."""
    value = _SHAPES[name]
    masked = mask_secrets(f"refresh failed with {value} for the account")
    assert value not in masked and _FILL not in masked
    assert masked.startswith("refresh failed with ") and masked.endswith(" for the account")


@pytest.mark.parametrize(
    "template",
    [
        "access_token={v}",
        "refresh_token={v}&grant_type=refresh_token",
        "client_secret: {v}",
        '{{"access_token": "{v}", "expires_in": 3599}}',
        "'id_token': '{v}'",
        "X-Api-Key={v}",
    ],
)
def test_a_labelled_value_is_masked_whatever_surrounds_the_label(template: str) -> None:
    """`access_token=` was not matched: the old rule wanted a word boundary before `token`,
    and an underscore is a word character. A quoted JSON form was not matched either."""
    masked = mask_secrets(template.format(v=_FILL))
    assert _FILL not in masked
    assert MASK in masked


@pytest.mark.parametrize(
    "text",
    [
        "input_tokens=4098 output_tokens=120",
        "prompt_tokens: 123456 of 6144 allowed",
        "scale 1//2 and version ya29 are ordinary words",
        "4/0 is not a code and tvly is a name",
        "sync finished: 3 items at 12:34:56",
    ],
)
def test_counts_and_ordinary_words_are_left_alone(text: str) -> None:
    """A token count is a number the owner needs to read; only a value with a letter in it is
    treated as a secret."""
    assert mask_secrets(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "client_secret=" + "9834720193" + "84",
        "db_password: " + "1234567890" + "1",
        "session_token=" + "0" * 16,
    ],
)
def test_an_all_digit_secret_under_a_compound_label_is_masked(text: str) -> None:
    """A secret can be digits only. The rule keeps a count readable by excluding a short plain
    number, not by requiring a letter in the value."""
    value = text.split("=")[-1].split(": ")[-1]
    masked = mask_secrets(text)
    assert value not in masked and MASK in masked


@pytest.mark.parametrize(
    "text",
    [
        "total_tokens=123456789",
        "cache_read_input_tokens: 204800, output_tokens: 1024",
        'usage {"input_tokens": 6144, "max_tokens": 1024}',
    ],
)
def test_a_plain_count_of_up_to_nine_digits_stays_readable(text: str) -> None:
    assert mask_secrets(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "client_secret=" + "123" + "456",
        "db_password: " + "1234" + "567",
        "session_token=" + "1234" + "5678",
        "api_key=" + "12345" + "6789",
        "refresh_token=" + "123456" + ")abcdef",
        "(session_token=" + "654321" + ")",
    ],
)
def test_only_a_count_label_is_exempt_never_a_short_number_under_a_credential_label(
    text: str,
) -> None:
    """The exemption follows the label, not the value: `...tokens` is a count, while a short
    all-digit value under any other label (a PIN, a numeric secret) is a credential."""
    digits = "".join(ch for ch in text.split("=")[-1].split(": ")[-1] if ch.isdigit())
    masked = mask_secrets(text)
    assert digits not in masked and MASK in masked


def test_a_count_next_to_a_closing_bracket_stays_readable() -> None:
    text = 'usage (input_tokens=123456) {"output_tokens": 654321} [total_tokens=777777]'
    assert mask_secrets(text) == text

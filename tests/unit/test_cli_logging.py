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

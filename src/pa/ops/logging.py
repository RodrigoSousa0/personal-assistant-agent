"""The John AI log file: rotating, queued and content-free by construction (comparison item 8).

`<data dir>/logs/john.log` holds category and class names, IDs and counts, never a message body,
a title, a prompt or a token. Two things make that true:

- callers log through `log_activity`, whose fields are validated against fixed shapes (an area, a
  code, an ID, a count, a source name), so free text cannot reach the file by that road, and the
  formatter prints an exception's class name, never its message or traceback;
- a filter on the handler masks token-shaped strings and `bot<token>` URL fragments in whatever
  else is logged, as a second layer, not as permission to log more.

Records go through a `QueueHandler`, so a slow disk never blocks the poller or the worker, and one
`RotatingFileHandler` (2 files of 2 MB) writes them. On Windows a log file that another process
has open raises `PermissionError` at rollover; the handler then keeps writing to the old file
instead of crashing the process. The structure follows Hermes `hermes_logging.py` and the masking
idea its `agent/redact.py` (NousResearch/hermes-agent@5938f04aacee521c07e6e896f68b9e33f33a3697,
MIT, see docs/upstream-reuse.md); the 1,400-line redactor is not taken.

`john logs` reads this file back (`read_activity`). The file lives under the data directory,
never in the repository.
"""

from __future__ import annotations

import logging
import os
import queue
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from io import TextIOWrapper
from logging.handlers import QueueHandler, QueueListener, RotatingFileHandler
from pathlib import Path
from types import TracebackType

__all__ = [
    "ACTIVITY_LOGGER",
    "LOG_FILE",
    "ActivityRecord",
    "LogHandle",
    "TokenMaskFilter",
    "configure_logging",
    "log_activity",
    "log_path",
    "mask_secrets",
    "parse_activity_line",
    "read_activity",
]

LOG_DIR = "logs"
LOG_FILE = "john.log"
MAX_BYTES = 2_000_000
BACKUP_COUNT = 1
ACTIVITY_LOGGER = "pa.activity"
READ_TAIL_BYTES = 256_000

MASK = "[token]"
_TOKEN = re.compile(r"[0-9]{6,12}:[A-Za-z0-9_-]{30,}")
_BOT_URL = re.compile(r"/bot[0-9]{6,12}:[^/\s]*")
_BEARER = re.compile(r"(?i)\b(bearer|token|secret|password|api[_-]?key)(\s*[=:]\s*|\s+)\S{6,}")
# Credential shapes that are masked without a label in front of them: an exception text or a
# library line can carry the value on its own. One pattern for each shape this project handles.
_BARE_SECRETS = (
    re.compile(r"\bsk-ant-[A-Za-z0-9_-]{8,}"),  # the hosted model key (AD-34)
    re.compile(r"\bya29\.[A-Za-z0-9_.-]{20,}"),  # a Google access token
    re.compile(r"(?<![A-Za-z0-9])1//[A-Za-z0-9_-]{20,}"),  # a Google refresh token
    re.compile(r"\bGOCSPX-[A-Za-z0-9_-]{10,}"),  # a Google client secret
    re.compile(r"(?<![A-Za-z0-9])4/0A[A-Za-z0-9_-]{10,}"),  # a Google authorisation code
    re.compile(r"\btvly-[A-Za-z0-9_-]{8,}"),  # the web search key
)
# `access_token=...`, `"refresh_token": "..."`, `X-Api-Key: ...`: a name that contains one of the
# words, in any of the forms a URL, a header or a JSON body gives it. `_BEARER` alone missed
# these: it wants a word boundary before the word, and an underscore is a word character.
_LABELLED = re.compile(
    r"""(?ix)
    (
        ( [A-Za-z0-9_-]* (?:token|secret|password|api[_-]?key) [A-Za-z0-9_-]* )
        ["']? \s* [=:] \s* ["']?
    )
    ( [^\s"',;&]{6,} )
    """
)
# The one labelled value that is not a secret: a count. It is told apart by its label, never by
# how the value looks, because a credential can be a short number too (a PIN, a numeric secret).
_COUNT_LABEL_END = "tokens"
_COUNT_MAX_DIGITS = 9
_CLOSERS = "})]"


def _mask_labelled(match: re.Match[str]) -> str:
    label, value = match.group(2), match.group(3).rstrip(_CLOSERS)
    if (
        label.lower().endswith(_COUNT_LABEL_END)
        and value.isascii()
        and value.isdigit()
        and len(value) <= _COUNT_MAX_DIGITS
    ):
        return match.group(0)  # `input_tokens=4098`: the owner needs to read it
    return match.group(1) + MASK


_AREA = re.compile(r"[a-z_]{1,24}")
_REF = re.compile(r"[a-z]{2,6}_[A-Za-z0-9_.-]{1,64}")
# A source is a provider name or an MCP server name (letters, digits and hyphens).
_SOURCE = re.compile(r"[a-z][a-z0-9_-]{0,23}")
_LINE = re.compile(
    r"^(?P<at>\S+) INFO " + re.escape(ACTIVITY_LOGGER) + r" area=(?P<area>[a-z_]{1,24})"
    r" code=(?P<code>[a-z_]{1,32})(?: ref=(?P<ref>[a-z]{2,6}_[A-Za-z0-9_.-]{1,64}))?"
    r"(?: n=(?P<n>\d{1,9}))?(?: src=(?P<src>[a-z][a-z0-9_-]{0,23}))?$"
)


def mask_secrets(text: str) -> str:
    """Replace token-shaped strings, `bot<token>` URL parts and `token=...` values."""
    text = _BOT_URL.sub("/bot" + MASK, text)
    text = _TOKEN.sub(MASK, text)
    for shape in _BARE_SECRETS:
        text = shape.sub(MASK, text)
    text = _LABELLED.sub(_mask_labelled, text)
    return _BEARER.sub(lambda m: f"{m.group(1)}{m.group(2)}{MASK}", text)


class TokenMaskFilter(logging.Filter):
    """Masks secrets in the message of every record that passes (defence in depth)."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = mask_secrets(record.getMessage())
        record.msg, record.args = message, None
        return True


class SafeFormatter(logging.Formatter):
    """UTC ISO time, level, logger, message. An exception is its class name only: its message
    and traceback may carry content."""

    def __init__(self) -> None:
        super().__init__("%(asctime)s %(levelname)s %(name)s %(message)s")

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        return datetime.fromtimestamp(record.created, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    def formatException(
        self,
        ei: tuple[type[BaseException], BaseException, TracebackType | None]
        | tuple[None, None, None],
    ) -> str:
        return f"exception={ei[0].__name__}" if ei[0] is not None else ""


class SafeQueueHandler(QueueHandler):
    """`QueueHandler.prepare` formats the record in the producing thread and keeps the full
    traceback in it. Replace the exception by its class name there, before anything else sees it."""

    def prepare(self, record: logging.LogRecord) -> logging.LogRecord:
        if record.exc_info and record.exc_info[0] is not None:
            name = record.exc_info[0].__name__
            record = logging.makeLogRecord(record.__dict__)
            record.msg = f"{record.getMessage()} exception={name}"
            record.args = None
            record.exc_info = record.exc_text = None
        return super().prepare(record)


class SafeRotatingFileHandler(RotatingFileHandler):
    """A rollover that fails because the file is open elsewhere (Windows) does not raise. On POSIX
    the file is created owner-only (0600) from the start, rotated copies included."""

    def _open(self) -> TextIOWrapper:
        if os.name == "posix":
            descriptor = os.open(self.baseFilename, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            os.close(descriptor)
        return super()._open()

    def doRollover(self) -> None:
        try:
            super().doRollover()
        except OSError:
            if self.stream is None:  # the failed rollover closed the stream: reopen and go on
                self.stream = self._open()


def log_path(data_dir: Path) -> Path:
    return data_dir / LOG_DIR / LOG_FILE


class LogHandle:
    """Stops the listener thread and flushes the file; also a context manager for tests."""

    def __init__(
        self,
        listener: QueueListener,
        handler: logging.Handler,
        root: logging.Logger,
        queue_handler: logging.Handler,
    ) -> None:
        self._listener = listener
        self._file = handler
        self._root = root
        self._queue_handler = queue_handler

    def stop(self) -> None:
        self._root.removeHandler(self._queue_handler)
        self._listener.stop()
        self._file.close()

    def __enter__(self) -> LogHandle:
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()


def configure_logging(
    data_dir: Path, *, level: int = logging.INFO, logger: logging.Logger | None = None
) -> LogHandle:
    """Send the `pa` loggers to `<data dir>/logs/john.log` through a queue. Call once from the
    entry point; the returned handle stops the writer thread."""
    path = log_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name == "posix":
        path.parent.chmod(0o700)  # owner only, also when the folder already existed
    file_handler = SafeRotatingFileHandler(
        path, maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT, encoding="utf-8", delay=True
    )
    file_handler.setFormatter(SafeFormatter())
    records: queue.Queue[logging.LogRecord] = queue.Queue(-1)
    listener = QueueListener(records, file_handler, respect_handler_level=True)
    target = logger or logging.getLogger("pa")
    target.setLevel(level)
    queue_handler = SafeQueueHandler(records)
    queue_handler.addFilter(TokenMaskFilter())
    target.addHandler(queue_handler)
    listener.start()
    return LogHandle(listener, file_handler, target, queue_handler)


# --- activity records ----------------------------------------------------------------------------


def log_activity(
    area: str,
    code: str,
    *,
    ref: str | None = None,
    count: int | None = None,
    source: str | None = None,
) -> None:
    """One content-free activity line. Every field must have its fixed shape; a field that does
    not is dropped, never written."""
    parts = [f"area={area if _AREA.fullmatch(area) else 'other'}"]
    parts.append(f"code={code if _AREA.fullmatch(code) else 'other'}")
    if ref is not None and _REF.fullmatch(ref):
        parts.append(f"ref={ref}")
    if count is not None and 0 <= count < 10**9:
        parts.append(f"n={count}")
    if source is not None and _SOURCE.fullmatch(source):
        parts.append(f"src={source}")
    logging.getLogger(ACTIVITY_LOGGER).info(" ".join(parts))


@dataclass(frozen=True, slots=True)
class ActivityRecord:
    at: datetime
    area: str
    code: str
    ref: str | None
    count: int | None
    source: str | None


def parse_activity_line(line: str) -> ActivityRecord | None:
    """One log line as an activity record, or None for any other line (a hand-edited or damaged
    line is skipped, never shown)."""
    match = _LINE.match(line.rstrip("\n"))
    if match is None:
        return None
    try:
        at = datetime.fromisoformat(match["at"].replace("Z", "+00:00"))
    except ValueError:
        return None
    return ActivityRecord(
        at=at,
        area=match["area"],
        code=match["code"],
        ref=match["ref"],
        count=None if match["n"] is None else int(match["n"]),
        source=match["src"],
    )


def read_activity(path: Path, *, tail_bytes: int = READ_TAIL_BYTES) -> Sequence[ActivityRecord]:
    """The activity records at the end of the log and of its rotated copy, oldest first."""
    records: list[ActivityRecord] = []
    for candidate in (path.with_name(path.name + ".1"), path):
        try:
            with candidate.open("rb") as stream:
                stream.seek(0, 2)
                size = stream.tell()
                stream.seek(max(0, size - tail_bytes))
                text = stream.read().decode("utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            record = parse_activity_line(line)
            if record is not None:
                records.append(record)
    return records

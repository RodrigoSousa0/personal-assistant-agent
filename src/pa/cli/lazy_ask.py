"""The terminal's ask path, built on the first question.

Kept apart from `pa.cli.ask` because that module pulls in the model libraries (seconds at start-up)
and a session that never asks must not pay for them. `LazyCliAsk` needs only the fixed texts and
the instance lock check; the real `CliAsk` is imported by whoever builds it.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from pa.channel.fallback_text import fallback
from pa.channel.inbound import HELP_TEXT
from pa.channel.transport_language import cli_language
from pa.core.results import PaError
from pa.ops.run_status import lock_is_held

if TYPE_CHECKING:
    from pa.cli.ask import CliAsk

__all__ = ["MODEL_LOCK_NAME", "RUNNING_LINE", "SESSION_BUSY_LINE", "LazyCliAsk"]

# Shown instead of an answer while `pa run` is up on the local model: it is that process's.
RUNNING_LINE = "John AI is running, so ask on Telegram, or stop `john run` to ask here."
SESSION_BUSY_LINE = "Another John AI session is thinking right now. Ask again in a moment."
MODEL_LOCK_NAME = "john-model"  # `<data dir>/john-model.instance.lock`


class LazyCliAsk:
    """The ask path built on the first question, so a session that never asks never builds a model
    client. `available` says whether there is anything to ask against (a paired control
    connection); without it a question gets the help text, as in the Telegram loop without a
    conversation. While `pa run` is up it answers with `RUNNING_LINE` without building anything,
    unless `beside_run` (D11.13): the hosted Claude model has no GPU or resident model to share, so
    the caller that built the session from the settings says a terminal question may be answered
    beside `john run`. This class never reads settings or the environment itself."""

    reports_activity = True  # `answer` takes `on_activity` (the session's activity lines)

    def __init__(
        self,
        build: Callable[[], CliAsk | None],
        *,
        available: bool,
        db_path: Path | None = None,
        beside_run: bool = False,
    ) -> None:
        self._build = build
        self._available = available
        self._db = db_path
        self._beside_run = beside_run
        self._real: CliAsk | None = None

    @property
    def available(self) -> bool:
        return self._available

    def answer(
        self, text: str, *, on_activity: Callable[[str, str | None], None] | None = None
    ) -> str:
        if self._db is not None and not self._beside_run and lock_is_held(self._db):
            return RUNNING_LINE
        if self._real is None:
            try:
                self._real = self._build()
            except PaError as exc:
                # No key, or a Claude model the class cannot run: one sentence and back to the
                # prompt. Nothing is kept, so the next question looks again (D1.7e item 7). The
                # class exists only once the hosted module is loaded, so it is looked up there.
                refused = getattr(
                    sys.modules.get("pa.agents.hosted_wait"), "HostedBuildRefused", ()
                )
                if not isinstance(exc, refused):
                    raise
                key = getattr(exc, "key", None)
                return fallback(key, cli_language()) if key else exc.failure.message
        if self._real is None:
            return HELP_TEXT
        return self._real.answer(text, on_activity=on_activity)

    def confirm_pending(self) -> list[str]:
        """The y/N prompts the last reply asked for, put to the owner now; nothing before the
        first question."""
        return [] if self._real is None else self._real.confirm_pending()

    def close(self) -> None:
        if self._real is not None:
            self._real.close()

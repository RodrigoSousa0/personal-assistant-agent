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
from pa.cli.harness_client import not_listening
from pa.core.results import PaError
from pa.ops.run_status import lock_is_held

if TYPE_CHECKING:
    from pa.cli.ask import CliAsk
    from pa.cli.harness_client import HarnessClient

__all__ = ["MODEL_LOCK_NAME", "SESSION_BUSY_LINE", "LazyCliAsk"]

SESSION_BUSY_LINE = "Another John AI session is thinking right now. Ask again in a moment."
MODEL_LOCK_NAME = "john-model"  # `<data dir>/john-model.instance.lock`


class LazyCliAsk:
    """The ask path built on the first question, so a session that never asks never builds a model
    client. `available` says whether there is anything to ask against (a paired control
    connection); without it a question gets the help text, as in the Telegram loop without a
    conversation. While `pa run` is up the question goes through its app API (`harness`), never to a
    model of this process: there is one model user. This class never reads settings or the
    environment itself."""

    reports_activity = True  # `answer` takes `on_activity` (the session's activity lines)

    def __init__(
        self,
        build: Callable[[], CliAsk | None],
        *,
        available: bool,
        db_path: Path | None = None,
        harness: HarnessClient | None = None,
    ) -> None:
        self._harness = harness
        self._build = build
        self._available = available
        self._db = db_path
        self._real: CliAsk | None = None

    @property
    def available(self) -> bool:
        return self._available

    def answer(
        self, text: str, *, on_activity: Callable[[str, str | None], None] | None = None
    ) -> str:
        if self._db is not None and lock_is_held(self._db):
            # `john run` owns the model: ask it through the app API. Failing is a typed refusal,
            # never a model of this process (H2a).
            if self._harness is None:
                raise not_listening()
            return self._harness.answer(text, on_activity=on_activity)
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
        held = [] if self._harness is None else self._harness.confirm_pending()
        return held + ([] if self._real is None else self._real.confirm_pending())

    def approve(self, action_id: str, *, deny: bool = False) -> str | None:
        """Approve or deny by ID through the app while `john run` and its app are up; None means
        the caller takes today's local path (no `john run`, or the app unusable)."""
        harness = self._harness
        if harness is None or self._db is None or not lock_is_held(self._db):
            return None
        return harness.approve(action_id, deny=deny) if harness.usable() else None

    def stop(self) -> str | None:
        """`/stop` for the turn `john run` is answering; None when there is no `john run` to ask
        (the local channel answers "nothing is running")."""
        harness = self._harness
        if harness is None or self._db is None or not lock_is_held(self._db):
            return None
        return harness.stop() if harness.usable() else None

    def stop_waiting(self) -> None:
        if self._harness is not None:
            self._harness.stop_waiting()

    def late_answers(self) -> list[str]:
        return [] if self._harness is None else list(self._harness.late_answers())

    def close(self) -> None:
        try:
            if self._harness is not None:
                self._harness.close()
        finally:
            if self._real is not None:
                self._real.close()

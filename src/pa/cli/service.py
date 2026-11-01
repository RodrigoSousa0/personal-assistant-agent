"""`john service install|status|uninstall`: the screens for Windows autostart (D11.3c).

The task itself is `pa.ops.service`; this module is the voice and the layout, in the style of the
other admin screens (`pairing`, `doctor`): a title, a verdict first, rows with a fix under each
problem, and the next command last. Everything printed is fixed text, a count or a number: no
message, task title, account name or folder is shown by default (`--verbose` adds the program and
the folder the task starts in, which are paths on this computer), and `--json` carries the same
facts as plain flags.

An admin verb, not an owner chat command: it changes this computer's start-up, so it exists in the
shell only and is not in the Telegram menu, the session's `/help` or the command parity table.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass

from pa.cli import screens
from pa.cli.render import Fix, Marker, Row, Ui, t
from pa.cli.theme import Role
from pa.ops.service import (
    JOHN_INSTALL_HINT,
    LAST_RESULT_NOT_RUN,
    LAST_RESULT_RUNNING,
    LAST_RESULT_STOPPED,
    LOGON_DELAY,
    RESTART_COUNT,
    ServiceError,
    ServiceHost,
    ServiceProblem,
    TaskStatus,
    install,
    read_status,
    uninstall,
)

__all__ = ["ServiceContext", "run_service", "status_to_json"]

TITLE = "John AI autostart"

# What happened, why if known, and the one fix. Windows' own wording is never shown: it may be
# localized and may name paths.
PROBLEM_COPY: dict[ServiceProblem, tuple[str, str | None, str]] = {
    ServiceProblem.NOT_WINDOWS: (
        "Autostart is only available on Windows.",
        "John AI starts at sign-in through the Windows Task Scheduler. "
        "Linux and macOS are not covered.",
        "Use a systemd user service (Linux) or a launchd agent (macOS) that runs `john run`, "
        "or keep `john run` open in a terminal.",
    ),
    ServiceProblem.NO_USER: (
        "John AI could not tell which Windows account this is.",
        None,
        "Run it from a normal Windows terminal: `john service install`",
    ),
    ServiceProblem.NOT_INSTALLED: (
        "John AI is not installed as a command yet.",
        None,
        f"Run `{JOHN_INSTALL_HINT}` once, then try again.",
    ),
    ServiceProblem.UNSAFE_LAUNCHER: (
        "John AI will not start the john command from where it is.",
        "It is on a network path, in a folder other accounts may write to, or its name has "
        "characters the command shell reads as operators.",
        f"Run `{JOHN_INSTALL_HINT}` again: it installs John AI under your own profile.",
    ),
    ServiceProblem.NOT_OURS: (
        "A task named John AI is already in the Windows Task Scheduler, and John AI did not "
        "create it.",
        "John AI will not change or remove it.",
        "Rename or remove that task in the Windows Task Scheduler, then run "
        "`john service install`.",
    ),
    ServiceProblem.NO_FOLDER: (
        "John AI could not find a settings folder to start in.",
        "It starts in the folder that holds your `.env`, or in the data folder.",
        "`john onboard`",
    ),
    ServiceProblem.ACCESS_DENIED: (
        "Windows refused the request.",
        "John AI never asks for administrator rights, so it cannot get around this.",
        "Ask the owner of this computer, or keep `john run` open in a terminal.",
    ),
    ServiceProblem.TIMED_OUT: (
        "The Windows Task Scheduler did not answer in time.",
        None,
        "Try again: `john service status`",
    ),
    ServiceProblem.UNAVAILABLE: (
        "John AI could not start Windows' task tool (schtasks.exe).",
        None,
        "Open a new terminal window and try again: `john service status`",
    ),
    ServiceProblem.FAILED: (
        "Windows could not complete that.",
        "Run it again with --verbose for the exit code.",
        "Try again: `john service status`. Until it works, keep `john run` open in a terminal.",
    ),
}


@dataclass(frozen=True, slots=True)
class ServiceContext:
    """What the three screens need besides the `Ui`; the program wires the real values and a test
    wires fakes."""

    host: ServiceHost
    data_dir: str
    set_up: bool  # installing needs a set-up John AI: `john run` would stop at once otherwise
    running: Callable[[], bool]  # is `john run` up right now (the instance lock is held)
    read: Callable[[str], str]
    tty: bool
    out: Callable[[str], None]
    as_json: bool = False
    yes: bool = False


def run_service(command: str, ui: Ui, ctx: ServiceContext) -> int:
    """Run one of the three verbs. 0 when it did what was asked (or there was nothing to do), 1
    when it was refused or failed and the screen said what to do."""
    if command == "install":
        return _install(ui, ctx)
    if command == "status":
        return _status(ui, ctx)
    return _uninstall(ui, ctx)


def _problem(ui: Ui, ctx: ServiceContext, exc: ServiceError) -> int:
    if ctx.as_json:
        _emit(ctx, {"schema": 1, "error": exc.problem.value})
        return 1
    what, why, do = PROBLEM_COPY[exc.problem]
    category = exc.problem.value + ("" if exc.code is None else f", exit {exc.code}")
    ui.error(what, why, ui.fix_copy(do), category=category)
    return 1


def _emit(ctx: ServiceContext, document: dict[str, object]) -> None:
    ctx.out(json.dumps(document, indent=2, sort_keys=True) + "\n")


# --- install ---------------------------------------------------------------------------------


def _install(ui: Ui, ctx: ServiceContext) -> int:
    if not ctx.host.supported:
        return _problem(ui, ctx, ServiceError(ServiceProblem.NOT_WINDOWS))
    if not ctx.set_up:
        ui.error(
            "John AI is not set up yet, so there is nothing to start.",
            None,
            ui.fix_copy("`john onboard`"),
        )
        return 1
    if not ctx.yes:
        if not ctx.tty:
            screens.draw_not_a_terminal(ui)
            return 1
        ui.line(t("Create the Task Scheduler task ", ("John AI", Role.ID), "?"))
        ui.para(
            "It starts John AI when you sign in to Windows, as you and not as administrator. "
            "It stores no password."
        )
        answer = ui.read_line(ctx.read, t("Create it? ", ("[Y/n]", Role.MUTED), ": "), tty=ctx.tty)
        if answer.strip().lower() not in {"", "y", "yes"}:
            ui.note(Marker.SKIPPED, "Nothing was changed.")
            return 1
    try:
        with ui.spinner("Setting up autostart"):
            result = install(ctx.host, ctx.data_dir)
    except ServiceError as exc:
        return _problem(ui, ctx, exc)
    done = "Autostart updated." if result.updated else "Autostart installed."
    ui.note(Marker.DONE, done, " John AI starts when you sign in to Windows.")
    delay = int(LOGON_DELAY.removeprefix("PT").removesuffix("S"))
    ui.para(
        f"It starts about {delay} seconds after you sign in. If it stops, Windows starts it "
        f"again, up to {RESTART_COUNT} times.",
        indent=2,
        muted=True,
    )
    if result.env_left_behind:
        ui.note(
            Marker.ATTENTION,
            "The .env in this folder is not used by autostart. Move it to your data folder "
            "(john doctor shows where).",
        )
    if ui.verbose:
        ui.para(f"Program: {result.command}", indent=2, muted=True)
        ui.para(f"Folder: {result.working_dir}", indent=2, muted=True)
    if ctx.running():
        ui.note(
            Marker.ATTENTION,
            "John AI is running now, so nothing changes until you sign in next time.",
        )
    ui.fix(
        ui.fix_copy("`john service status` shows it, and `john logs` shows what John AI does."),
        indent=2,
    )
    return 0


# --- status ----------------------------------------------------------------------------------


def _last_start(code: int | None) -> tuple[Marker, str, str | None]:
    """The task's last result as a marker, words and, for a problem, the fix."""
    if code is None:
        return Marker.SKIPPED, "not known", None
    if code == LAST_RESULT_RUNNING:
        return Marker.DONE, "still running", None
    if code == LAST_RESULT_NOT_RUN:
        return Marker.SKIPPED, "has not started yet", None
    if code == 0:
        return Marker.DONE, "ended normally", None
    if code == LAST_RESULT_STOPPED:
        return Marker.ATTENTION, "was stopped", "`john logs` shows what it did before that."
    return (
        Marker.ATTENTION,
        f"failed (code 0x{code & 0xFFFFFFFF:08X})",
        "`john logs` shows what happened.",
    )


def _last_word(code: int | None) -> str:
    if code is None:
        return "unknown"
    if code == LAST_RESULT_RUNNING:
        return "running"
    if code == LAST_RESULT_NOT_RUN:
        return "not_run"
    if code == 0:
        return "ok"
    return "stopped" if code == LAST_RESULT_STOPPED else "failed"


def status_to_json(status: TaskStatus, *, running: bool) -> dict[str, object]:
    """The same facts as the screen, as flags and a number. Nothing from Windows is copied
    through, and no account name or path."""
    return {
        "schema": 1,
        "supported": True,
        "task": "John AI",
        "installed": status.installed,
        "enabled": status.enabled,
        "program_found": status.target_exists,
        "recognised": status.ours,
        "running": running,
        "last_result": _last_word(status.last_result) if status.installed else None,
        "last_result_code": status.last_result,
        "next_start": (
            "sign_in" if status.installed and status.ours and status.enabled is not False else None
        ),
    }


def _status(ui: Ui, ctx: ServiceContext) -> int:
    if not ctx.host.supported:
        return _problem(ui, ctx, ServiceError(ServiceProblem.NOT_WINDOWS))
    try:
        with ui.spinner("Asking the Windows Task Scheduler"):
            status = read_status(ctx.host)
    except ServiceError as exc:
        return _problem(ui, ctx, exc)
    running = ctx.running()
    if ctx.as_json:
        _emit(ctx, status_to_json(status, running=running))
        return 0
    ui.title(TITLE, "Windows sign-in")
    ui.blank()
    if not status.installed:
        ui.verdict(
            Marker.TODO_OPTIONAL, "Autostart is off.", "John AI starts only when you run it."
        )
        ui.fix(ui.fix_copy("`john service install`"), indent=2)
        return 0
    if status.ours is not True:
        ui.verdict(
            Marker.ATTENTION, "A task named John AI is there, but John AI did not create it."
        )
        ui.fix(
            ui.fix_copy(
                "Rename or remove it in the Windows Task Scheduler. John AI will not touch it."
            ),
            indent=2,
        )
        return 0
    rows = _rows(ui, status, running)
    problems = any(row.marker is Marker.ATTENTION for row in rows)
    if problems:
        ui.verdict(Marker.ATTENTION, "Autostart needs attention.")
    else:
        ui.verdict(Marker.DONE, "Autostart is on.", "John AI starts when you sign in.")
    ui.blank()
    width = ui.label_width(rows)
    for row in rows:
        ui.row(row.marker, row.label, row.detail, fix=row.fix, label_width=width)
    ui.blank()
    ui.line(ui.copy_line("See what it does: `john logs`. Remove it: `john service uninstall`."))
    return 0


def _rows(ui: Ui, status: TaskStatus, running: bool) -> list[Row]:
    reinstall: tuple[Fix, ...] = (ui.fix_copy("`john service install`"),)
    rows = [Row(Marker.DONE, "Task", "installed")]
    if status.enabled is False:
        rows.append(Row(Marker.ATTENTION, "Enabled", "no", reinstall))
    elif status.enabled is True:
        rows.append(Row(Marker.DONE, "Enabled", "yes"))
    if status.target_exists is False:
        rows.append(Row(Marker.ATTENTION, "Program", "missing, it may have moved", reinstall))
    elif status.target_exists is True:
        rows.append(Row(Marker.DONE, "Program", "found"))
    rows.append(
        Row(Marker.DONE, "Running", "yes") if running else Row(Marker.SKIPPED, "Running", "not now")
    )
    marker, words, fix = _last_start(status.last_result)
    rows.append(
        Row(marker, "Last start", words, () if fix is None else (ui.fix_copy(fix),)),
    )
    if status.enabled is False:
        rows.append(Row(Marker.SKIPPED, "Next start", "not while it is off"))
    else:
        rows.append(Row(Marker.DONE, "Next start", "when you next sign in"))
    return rows


# --- uninstall -------------------------------------------------------------------------------


def _uninstall(ui: Ui, ctx: ServiceContext) -> int:
    if not ctx.host.supported:
        return _problem(ui, ctx, ServiceError(ServiceProblem.NOT_WINDOWS))
    try:
        with ui.spinner("Asking the Windows Task Scheduler"):
            status = read_status(ctx.host)
    except ServiceError as exc:
        return _problem(ui, ctx, exc)
    if not status.installed:
        ui.note(Marker.SKIPPED, "Autostart is not installed. Nothing to remove.")
        return 0
    if status.ours is not True:
        return _problem(ui, ctx, ServiceError(ServiceProblem.NOT_OURS))
    if not ctx.yes:
        if not ctx.tty:
            screens.draw_not_a_terminal(ui)
            return 1
        ui.line(t("Remove the Task Scheduler task ", ("John AI", Role.ID), "?"))
        ui.para("John AI will no longer start when you sign in. Your data and settings stay.")
        answer = ui.read_line(ctx.read, t("Remove it? ", ("[y/N]", Role.MUTED), ": "), tty=ctx.tty)
        if answer.strip().lower() not in {"y", "yes"}:
            ui.note(Marker.SKIPPED, "Nothing was removed.")
            return 1
    try:
        with ui.spinner("Removing the task"):
            uninstall(ctx.host)
    except ServiceError as exc:
        return _problem(ui, ctx, exc)
    ui.note(Marker.DONE, "Autostart removed. John AI no longer starts when you sign in.")
    if ctx.running():
        ui.note(
            Marker.ATTENTION,
            "John AI is running now and keeps running until you stop it or sign out.",
        )
    ui.fix(ui.fix_copy("`john service install` turns it on again."), indent=2)
    return 0

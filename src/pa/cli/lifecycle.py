"""`john update` and `john uninstall`: the screens of the installed command (D11.5).

The work is `pa.ops.install` (the same argument lists the installer ran, a fast-forward of the
recorded checkout, the removal of the shim, the user PATH entry and the private environment); this
module is the voice: a verdict first, one fix line under every refusal, and a question before
anything is removed. Nothing printed names a message, a token or a model prompt; the only paths
shown are the owner's own John AI folders.

Both are shell verbs of the installed command. The router, the session and Telegram do not know
them, so they are not in `OWNER_COMMAND_VERBS`: changing what is installed on this computer is not
something to do from a chat.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from pa.cli import screens
from pa.cli.render import Marker, Ui, t
from pa.cli.theme import Role
from pa.ops.config import default_data_dir
from pa.ops.install import (
    InstallHost,
    UpdateProblem,
    UpdateResult,
    install_command,
    owner_command,
    read_record,
    remove_install,
    update,
)
from pa.ops.service import ServiceError, ServiceHost, is_installed, uninstall

__all__ = ["LifecycleContext", "run_uninstall", "run_update"]

SHORT = 7


@dataclass(frozen=True, slots=True)
class LifecycleContext:
    """What the two screens need besides the `Ui`; the program wires the real values and a test
    wires fakes."""

    host: InstallHost
    data_dir: Path
    running: Callable[[], bool]  # is `john run` up right now (the instance lock is held)
    read: Callable[[str], str]
    tty: bool
    out: Callable[[str], None]
    as_json: bool = False
    yes: bool = False
    delete_data: bool = False
    service: ServiceHost | None = None  # the Task Scheduler seam (D11.3c)
    default_data: Path | None = None  # John AI's own data folder; default `default_data_dir()`


def _emit(ctx: LifecycleContext, document: dict[str, object]) -> None:
    ctx.out(json.dumps(document, indent=2, sort_keys=True) + "\n")


# --- update ---------------------------------------------------------------------------------------


def _update_copy(result: UpdateResult, installer: str) -> tuple[str, str | None, str]:
    """What happened, why if known, and the one fix, for a refusal."""
    source, branch = result.source, result.branch
    switch = f'git -C "{source}" switch {branch}'
    again = owner_command("update")
    match result.problem:
        case UpdateProblem.NOT_INSTALLED:
            return (
                "John AI was not set up by the installer, so it cannot update itself.",
                "There is no install record on this computer: john is running from a checkout.",
                f"Run `{installer}` from the folder you cloned, or update that folder with git.",
            )
        case UpdateProblem.BAD_CHANNEL:
            return (
                "The branch John AI follows is not usable.",
                "The install record holds a name that is not a branch name.",
                f"Run `{installer}` again from the folder you cloned.",
            )
        case UpdateProblem.SOURCE_GONE:
            return (
                "The folder John AI was installed from is gone.",
                "Updating pulls new versions into that folder.",
                f"Clone John AI again and run `{installer}` there.",
            )
        case UpdateProblem.NOT_GIT:
            return (
                "The folder John AI was installed from is not a git checkout.",
                "Updating needs the cloned folder, not a downloaded copy.",
                f"Clone John AI with git and run `{installer}` there.",
            )
        case UpdateProblem.GIT_MISSING:
            return (
                "Updating needs Git and it is not installed.",
                None,
                f"Install Git, then run `{again}` again.",
            )
        case UpdateProblem.WRONG_BRANCH:
            return (
                f"The John AI folder is not on the branch it follows ({branch}), "
                "so nothing was changed.",
                "An update only moves the branch that was recorded at install time.",
                f"`{switch}`",
            )
        case UpdateProblem.DIRTY:
            return (
                "The John AI folder has changes of its own, so nothing was changed.",
                "An update never overwrites or merges your changes.",
                f'Save or undo them (`git -C "{source}" status` lists them), then run `{again}`.',
            )
        case UpdateProblem.FETCH_FAILED:
            return (
                "John AI could not reach the place it updates from.",
                "Nothing was changed.",
                f"Check your connection, then run `{again}` again.",
            )
        case UpdateProblem.REMOTE_CHANGED:
            return (
                "The John AI folder fetches from a different address than the one it was "
                "installed from, so nothing was fetched.",
                "An update only follows the address that was recorded at install time.",
                f"If you changed it yourself, run `{installer}` again to record the new address.",
            )
        case UpdateProblem.REMOTE_NOT_HTTPS:
            return (
                "John AI only updates from an https address, and none was recorded for this "
                "folder.",
                None,
                f"Clone John AI over https and run `{installer}` there.",
            )
        case UpdateProblem.NOT_FAST_FORWARD:
            return (
                "The new version does not follow on from the one in your folder, so nothing "
                "was changed.",
                f"Your copy of {branch} has commits the update does not have.",
                f'Undo them (`git -C "{source}" log` lists them), then run `{again}`.',
            )
        case UpdateProblem.INSTALL_FAILED:
            return (
                "The new version was downloaded but could not be installed.",
                "A program of John AI may still be open, which Windows does not let go of.",
                f"Close other John AI windows, then run `{again}` again. "
                f"If it keeps failing, run `{installer}`.",
            )
        case _:
            return ("John AI could not update.", None, f"Run `{again}` again.")


def run_update(ui: Ui, ctx: LifecycleContext, *, check: bool = False) -> int:
    """`john update [--check]`. 0 when it updated, is up to date, or (with `--check`) said which;
    1 when it was refused or failed and the screen said what to do."""
    installer = install_command(windows=ctx.host.windows)
    label = "Looking for a newer version" if check else "Updating John AI"
    recorded = read_record(ctx.host.layout().record)
    ui.title(
        "John AI update",
        f"follows {recorded.channel}" if recorded is not None else "not set up by the installer",
        strip_only=True,
    )
    with ui.spinner(label):
        result = update(ctx.host, check_only=check)
    if ctx.as_json:
        _emit(
            ctx,
            {
                "schema": 1,
                "ok": result.problem is None,
                "problem": None if result.problem is None else result.problem.value,
                "branch": result.branch,
                "behind": result.behind,
                "updated": result.reinstalled,
                "checked_only": result.checked_only,
            },
        )
        return 0 if result.problem is None else 1
    if result.problem is not None:
        what, why, fix = _update_copy(result, installer)
        ui.error_card(what, why, ui.fix_copy(fix), category=result.problem.value)
        return 1
    before, after = (result.before or "")[:SHORT], (result.after or "")[:SHORT]
    if check:
        if result.behind:
            ui.note(
                Marker.ATTENTION,
                f"A newer version of John AI is available ({_changes(result.behind)}).",
            )
            ui.fix(ui.fix_copy(f"`{owner_command('update')}`"), indent=2)
        else:
            ui.note(Marker.DONE, "John AI is up to date.", f" ({before})")
        return 0
    if result.reinstalled:
        moved = f"{before} {ui.glyphs.fix} {after}" if before != after else after
        ui.note(Marker.DONE, "John AI is updated", f" ({_changes(result.behind)}, {moved}).")
        ui.fix(ui.fix_copy(f"`{owner_command('doctor')}` checks that everything works."), indent=2)
        if ctx.running():
            ui.note(
                Marker.ATTENTION,
                "John AI is running and must be restarted to finish the update. Your data is "
                "backed up and upgraded at the next start.",
            )
    else:
        ui.note(Marker.DONE, "John AI is up to date.", f" ({after})")
    return 0


def _changes(count: int) -> str:
    return "1 new change" if count == 1 else f"{count} new changes"


# --- uninstall ------------------------------------------------------------------------------------


def _ask(ui: Ui, ctx: LifecycleContext, question: str) -> bool:
    """A yes/no question whose default is No."""
    answer = ui.read_line(ctx.read, t(question, " ", ("[y/N]", Role.MUTED), ": "), tty=ctx.tty)
    return answer.strip().lower() in {"y", "yes"}


# Files John AI writes into its data folder. A folder is deleted on request only if it is John
# AI's default data folder or holds one of them: never a folder that merely was named.
DATA_MARKERS = ("pa.db", "logs/john.log")


def _data_dir_target(ctx: LifecycleContext) -> Path | None:
    """The folder `--delete-data` may remove, resolved, or None. It must be John AI's default data
    folder or hold a file John AI writes (`DATA_MARKERS`); it must not be a drive root, the home
    folder or any folder above it, nor hold the install or the checkout it came from."""
    try:
        resolved = ctx.data_dir.resolve()
        home = ctx.host.home.resolve()
        default = (ctx.default_data or default_data_dir()).resolve()
    except OSError:
        return None
    if resolved == resolved.parent or resolved == home or resolved in home.parents:
        return None
    if resolved != default and not any((resolved / m).is_file() for m in DATA_MARKERS):
        return None
    layout = ctx.host.layout()
    record = read_record(layout.record)
    held = [layout.root.resolve()] + ([Path(record.source).resolve()] if record else [])
    if any(resolved == p or resolved in p.parents or p in resolved.parents for p in held):
        return None
    return resolved


def run_uninstall(ui: Ui, ctx: LifecycleContext) -> int:
    """`john uninstall [--yes] [--delete-data]`. Removes the john command, its environment and,
    on Windows, the autostart task, after a question whose default is No. The data folder is kept
    unless `--delete-data` was given *and* a second question naming the folder is answered yes
    (`--yes` does not answer that one)."""
    layout = ctx.host.layout()
    record = read_record(layout.record)
    if record is None:
        ui.note(
            Marker.SKIPPED,
            "John AI was not set up by the installer, so there is nothing to remove.",
        )
        return 0
    if ctx.running():
        ui.error(
            "John AI is running, so it cannot be removed now.",
            None,
            ui.fix_copy("Stop `john run`, then run `john uninstall` again."),
        )
        return 1
    if (not ctx.yes or ctx.delete_data) and not ctx.tty:
        screens.draw_not_a_terminal(ui)
        return 1
    data_dir = ctx.data_dir
    target = _data_dir_target(ctx) if ctx.delete_data else None
    if ctx.delete_data and target is None:
        ui.error(
            "John AI will not delete that folder.",
            f"{data_dir} is not John AI's data folder (it holds no John AI database).",
            ui.fix_copy("Delete the data folder yourself if you are sure."),
        )
        return 1
    if not ctx.yes:
        ui.line(t("Remove ", ("John AI", Role.ID), " from this computer?"))
        ui.para(
            "This removes the john command and John AI's private environment"
            + (", and the autostart task" if ctx.host.windows else "")
            + ". Your data stays where it is.",
            indent=2,
        )
        if not _ask(ui, ctx, "Remove it?"):
            ui.note(Marker.SKIPPED, "Nothing was changed.")
            return 1
    delete_data = False
    if ctx.delete_data:
        ui.line(t("Delete all of John AI's data in ", (str(target or data_dir), Role.ID), "?"))
        ui.para(
            "That is your database, settings and logs. It cannot be undone.", indent=2, muted=True
        )
        delete_data = _ask(ui, ctx, "Delete the data too?")
        if not delete_data:
            ui.note(Marker.SKIPPED, "The data stays.")

    autostart_removed = _remove_autostart(ui, ctx)
    report = remove_install(ctx.host, record)
    if ctx.as_json:
        _emit(
            ctx,
            {
                "schema": 1,
                "removed": report.shim or report.venv or report.deferred,
                "autostart_removed": autostart_removed,
                "data_deleted": delete_data,
            },
        )
    else:
        ui.note(Marker.DONE, "John AI is removed from this computer.")
        if autostart_removed:
            ui.para("The autostart task is gone too.", indent=2, muted=True)
        if report.deferred:
            ui.para(
                "The last files go a few seconds after this window closes.", indent=2, muted=True
            )
        if report.path_error:
            ui.note(Marker.ATTENTION, "John AI could not change your user PATH.")
            ui.fix(
                ui.fix_copy(
                    "Remove the JohnAI\\bin folder from your user PATH in Windows "
                    "(Settings, Environment Variables)."
                ),
                indent=2,
            )
        if not report.deferred and report.leftover is not None:
            ui.note(
                Marker.ATTENTION,
                f"Some files could not be removed yet: {report.leftover}",
            )
            ui.fix(ui.fix_copy("Delete that folder yourself once John AI is closed."), indent=2)
    if delete_data and target is not None:
        _delete_data(ui, ctx, target)
    elif not ctx.as_json:
        ui.para(f"Your data is still in {data_dir}.", indent=2, muted=True)
    if ctx.host.windows and not ctx.as_json:
        ui.para(
            "Passwords John AI saved stay in the Windows Credential Manager "
            "(search for personal-assistant-agent).",
            indent=2,
            muted=True,
        )
    return 0


def _remove_autostart(ui: Ui, ctx: LifecycleContext) -> bool:
    """The Task Scheduler task, only if there is one and John AI created it. A failure is said
    and does not stop the rest."""
    if not ctx.host.windows:
        return False
    service = ctx.service or ServiceHost()
    try:
        if not is_installed(service):
            return False
        return uninstall(service)
    except ServiceError:
        if not ctx.as_json:
            ui.note(
                Marker.ATTENTION,
                "The autostart task could not be removed.",
            )
            ui.fix(
                ui.fix_copy("Remove the task named John AI in the Windows Task Scheduler."),
                indent=2,
            )
        return False


def _delete_data(ui: Ui, ctx: LifecycleContext, data_dir: Path) -> None:
    shutil.rmtree(data_dir, ignore_errors=True)
    if data_dir.exists():
        ui.note(Marker.ATTENTION, f"Some of the data in {data_dir} could not be deleted.")
        return
    if not ctx.as_json:
        ui.note(Marker.DONE, "The data folder is deleted.")

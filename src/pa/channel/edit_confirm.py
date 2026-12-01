"""One tap to confirm a task or note change asked for in a turn that read other people's text
(D4.20, AD-30 5.2 and 12.2).

A chat turn that read third-party text (a message, a task extracted from one, a web page) may have
been steered by it, so it must not change anything lasting on its own. Before D4.20 the task and
memory tools refused outright and told the owner to start a new chat; a new chat made the same read
and was refused again, so a task that came from a message could never be finished from chat.

Now such a change becomes a `HeldEdit`: the exact change (kind, target, the target's revision when
it was shown, the new text or time) and a preview written by code. The model never confirms and
never sees a code. The transport shows the preview with a Yes and a No button (Telegram,
`present_edit`) or a y/N prompt (terminal, `prompt_edit`).

- **The code.** Both buttons carry one one-use code held in a `ConfirmationBook`, bound to
  (owner, channel, chat) and to the edit's digest; ten minutes, as the skill undo and the workflow
  switch-on use (`pa.channel.skill_confirm`, `pa.channel.workflow_switch`). A replayed, expired,
  foreign-chat or altered tap changes nothing. A restart forgets pending codes; the owner asks
  again.
- **What is held is what runs.** The digest covers every field. On a tap the target is read again,
  and a task or note that changed since the owner was asked is not touched (`stale_revision`).
- **Who confirms.** Only the owner's own tap, which the transport authenticated, or the owner's
  answer at their own terminal. Words in a message saying "approved" are source content: they can
  make the model ask, never confirm.

The calendar keeps its own confirmation (the gateway's `confirm_token` actions). Task and note edits
are not provider writes and have no capability in the action policy, so they are held here; moving
them into the `actions` table would need a core capability and a migration (reported in D4.20).
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime
from enum import StrEnum

from pa.actions.adapters import OwnerChannelAdapter, send_hold
from pa.actions.notice_buttons import (
    CONFIRMATION_TEMPLATE,
    ButtonKind,
    NoticeButton,
    with_buttons,
)
from pa.actions.outbox import Outbox
from pa.actions.proposals import ActionService
from pa.channel.confirmations import (
    ConfirmationResult,
    ConfirmationStatus,
    clean_preview,
    yes_answers,
)
from pa.channel.notifications import notify_owner_payload
from pa.channel.owner_text import GLYPHS, Mark, Marker, Styled, StyledBuilder, label
from pa.channel.result_lines import (
    DECLINED_REASON,
    NEEDS_CONFIRMATION_REASON,
    due_line,
    needs_confirmation_line,
    not_done,
    object_line,
    source_stays_line,
    step_done_line,
    task_added_line,
)
from pa.channel.transport_language import DEFAULT_LANGUAGE
from pa.core.canonical import payload_hash
from pa.core.clock import Clock, ensure_utc
from pa.core.ids import ConnectionId
from pa.core.models import (
    ActionState,
    DispatchOutcome,
    Obligation,
    ObligationState,
    OwnerInterface,
    StepState,
    TimeWindow,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import from_text, to_text
from pa.db.store import Store
from pa.memory.conversation import ConversationLog
from pa.memory.note_refs import short_id
from pa.memory.notes import Note, NoteSource, OwnerNotes
from pa.obligations.reminders import follow_up_time, snooze_reminder
from pa.obligations.service import COMPLETABLE_STATES, ObligationService, is_open
from pa.obligations.steps import StepService, step_words
from pa.ops.logging import log_activity
from pa.web.confirm import Binding, ConfirmationBook, Decided, HeldItem, Issued, Redeemed

EDIT_YES_PREFIX = "ey"  # button token = prefix + code; the two buttons need distinct tokens
EDIT_NO_PREFIX = "en"
EDIT_CHANNEL = "telegram"
NEEDS_CONFIRMATION_RESULT = (
    "needs_confirmation: the owner is asked to confirm; nothing has changed yet."
    " Do not call this tool again."
)

__all__ = [
    "EDIT_CHANNEL",
    "EDIT_NO_PREFIX",
    "EDIT_YES_PREFIX",
    "NEEDS_CONFIRMATION_RESULT",
    "ChatEdits",
    "EditAnswer",
    "EditKind",
    "HeldEdit",
    "apply_edit",
    "edit_is_stale",
    "edit_notice",
    "edit_subject",
    "note_revision",
    "present_edit",
    "prompt_edit",
]


class EditKind(StrEnum):
    TASK_CREATE = "task_create"
    TASK_DONE = "task_done"
    TASK_SNOOZE = "task_snooze"
    TASK_ACCEPT = "task_accept"
    TASK_DISMISS = "task_dismiss"
    # AD-37 (TV2-a): the owner's edits a chat turn may ask for.
    TASK_RESCHEDULE = "task_reschedule"
    TASK_WAIT = "task_wait"
    TASK_RESUME = "task_resume"
    TASK_STEP_DONE = "task_step_done"
    NOTE_UPDATE = "note_update"
    NOTE_FORGET = "note_forget"
    NOTE_PIN = "note_pin"
    NOTE_UNPIN = "note_unpin"


# The held task changes. Every kind added here is applied by `_apply_task`: the first group pins
# the task's revision (`HeldEdit.revision`); a step change pins the step instead (`step_id` and
# `step_revision`), because a step change never moves the task's revision.
TASK_KINDS = frozenset(
    {
        EditKind.TASK_DONE,
        EditKind.TASK_SNOOZE,
        EditKind.TASK_ACCEPT,
        EditKind.TASK_DISMISS,
        EditKind.TASK_RESCHEDULE,
        EditKind.TASK_WAIT,
        EditKind.TASK_RESUME,
        EditKind.TASK_STEP_DONE,
    }
)


@dataclass(frozen=True, slots=True)
class HeldEdit:
    """One change waiting for the owner's tap, exactly as it will run.

    `target` is the obligation or note ID (empty for a new task); `revision` the target's revision
    when the owner was shown it (an obligation's revision, `note_revision` of a note). `text` is
    the new note text or the new task's title; `when` the snooze time (RFC 3339 UTC), the time a
    waiting task asks again (empty for the default), or the new task's or rescheduled task's due
    (the `TimeWindow` as JSON). A held step change names the step by `step_id` and the step's own
    `revision` at the time the owner was asked (`step_revision`), and leaves `revision` empty.
    `preview` is written by code from those fields. Every value comes from the tool's own
    validation and the store, never from a model as such."""

    kind: EditKind
    target: str = ""
    revision: str = ""
    text: str = ""
    when: str = ""
    preview: str = ""
    turn_id: str = ""
    message_id: str = ""
    derived_from: tuple[str, ...] = ()
    connection_id: str = ""
    chat_id: str = ""
    at: str = ""
    step_id: str = ""
    step_revision: str = ""

    def digest(self) -> str:
        fields = asdict(self)
        fields["kind"] = self.kind.value
        fields["derived_from"] = list(self.derived_from)
        return payload_hash(fields)


@dataclass(frozen=True, slots=True)
class EditAnswer:
    """The code-written line a tap ends with, and whether the change was made."""

    line: str
    applied: bool


def note_revision(note: Note) -> str:
    """What a held note edit pins: the text and when it last changed."""
    return payload_hash({"text": note.text, "updated_at": to_text(note.updated_at)})


def edit_subject(edit: HeldEdit) -> str:
    """What one held change is about, for the book's one-item-per-change rule (AD-38 D11):
    `edit:{kind}:{target}`. A new task has no target, so its title stands in; a step change is
    named by its task and step, so two steps of one task are two items. Read from typed fields,
    never from the preview."""
    if edit.kind is EditKind.TASK_CREATE:
        target = edit.text
    elif edit.kind is EditKind.TASK_STEP_DONE:
        target = f"{edit.target}:{edit.step_id}"
    else:
        target = edit.target
    return f"edit:{edit.kind.value}:{target}"


def _receipt(edit: HeldEdit) -> str:
    return hashlib.sha256(f"edit:{edit.digest()}".encode()).hexdigest()[:32]


# --- applying ------------------------------------------------------------------------------------


def _current_task(ctx: TrustedContext, store: Store, edit: HeldEdit) -> Obligation:
    found = ObligationService(store).get_obligation(ctx, edit.target)
    if found is None:
        raise PaError(ErrorCategory.STALE_REVISION, "that task no longer exists")
    if str(found.revision) != edit.revision:
        raise PaError(ErrorCategory.STALE_REVISION, "the task changed since the owner was asked")
    return found


def _current_note(ctx: TrustedContext, notes: OwnerNotes, edit: HeldEdit) -> Note:
    found = next((n for n in notes.list(ctx) if n.note_id == edit.target), None)
    if found is None:
        raise PaError(ErrorCategory.STALE_REVISION, "that note no longer exists")
    if note_revision(found) != edit.revision:
        raise PaError(ErrorCategory.STALE_REVISION, "the note changed since the owner was asked")
    return found


def _apply_step(
    ctx: TrustedContext, store: Store, edit: HeldEdit, now: datetime, language: str | None
) -> list[str]:
    """A held `step_done`: the step the owner was asked about, by its ID, and only if its own
    revision is still the one they saw (`stale_revision` otherwise, even when the task did not
    move). The task's revision is not compared: a step change never moves it, so a task that moved
    for another reason leaves the owner's tick valid."""
    try:
        step_revision = int(edit.step_revision)
    except ValueError:
        raise PaError(ErrorCategory.STALE_REVISION, "the held step has no revision") from None
    change = StepService(store).mark_pinned(
        ctx,
        edit.step_id,
        expected_revision=step_revision,
        state=StepState.DONE,
        now=now,
        obligation_id=edit.target,
    )
    found = ObligationService(store).get_obligation(ctx, edit.target)
    if found is None:
        raise PaError(ErrorCategory.STALE_REVISION, "that task no longer exists")
    step = change.step
    return [
        step_done_line(
            found.title, step.ordinal, step_words(step.kind, language), step.label, language
        )
    ]


def _apply_task(
    ctx: TrustedContext, store: Store, edit: HeldEdit, now: datetime, language: str | None
) -> list[str]:
    if edit.kind is EditKind.TASK_STEP_DONE:
        return _apply_step(ctx, store, edit, now, language)
    service = ObligationService(store)
    task = _current_task(ctx, store, edit)
    if edit.kind is EditKind.TASK_RESCHEDULE:
        moved = service.reschedule(
            ctx,
            task.obligation_id,
            due=TimeWindow.model_validate_json(edit.when),
            expected_revision=task.revision,
            now=now,
        )
        return [due_line("task_rescheduled", moved.title, moved.due, language)]
    if edit.kind is EditKind.TASK_WAIT:
        asked = from_text(edit.when) if edit.when else None
        waiting = service.wait_external(
            ctx, task.obligation_id, follow_up_at=asked, expected_revision=task.revision, now=now
        )
        return [
            object_line(
                "task_waiting",
                waiting.title,
                language,
                when=follow_up_time(ensure_utc(now), waiting.due, asked),
            )
        ]
    if edit.kind is EditKind.TASK_RESUME:
        resumed = service.resume(ctx, task.obligation_id, expected_revision=task.revision, now=now)
        return [object_line("task_resumed", resumed.title, language)]
    if edit.kind is EditKind.TASK_DONE:
        if task.state not in COMPLETABLE_STATES:
            raise PaError(ErrorCategory.INVALID_INPUT, f"that task is {task.state.value}")
        done = service.complete_by_owner(
            ctx,
            task.obligation_id,
            expected_revision=task.revision,
            receipt_key=_receipt(edit),
            now=now,
        )
        return [object_line("task_done", done.title, language)]
    if edit.kind is EditKind.TASK_SNOOZE:
        run_at = from_text(edit.when)
        if task.state is not ObligationState.ACTIVE or run_at <= ensure_utc(now):
            raise PaError(ErrorCategory.INVALID_INPUT, "the reminder can no longer move there")
        moved = snooze_reminder(
            store,
            ctx,
            task.obligation_id,
            expected_revision=task.revision,
            run_at=run_at,
            receipt_key=_receipt(edit),
            now=now,
        )
        return [object_line("task_snoozed", task.title, language, when=moved.run_at)]
    accept = edit.kind is EditKind.TASK_ACCEPT
    if task.state is ObligationState.PROPOSED:
        decided = service.decide_proposed(
            ctx, task.obligation_id, accept=accept, expected_revision=task.revision, now=now
        )
        word = "accepted" if accept else "dismissed"
        return [object_line(f"task_{word}", decided.title, language)]
    if not accept and is_open(task.state):
        cancelled = service.dismiss_open_task(
            ctx, task.obligation_id, expected_revision=task.revision, now=now
        )
        return [object_line("task_dismissed", cancelled.title, language)]
    raise PaError(ErrorCategory.INVALID_INPUT, f"that task is {task.state.value}")


def edit_is_stale(ctx: TrustedContext, store: Store, clock: Clock, edit: HeldEdit) -> bool:
    """True when a held edit can no longer be made as shown, so its item should leave the book:
    the owner's message it came from was erased, or its target is gone or has moved (a task's
    revision, a step's revision, a note's text). A store that cannot be read says False: the
    answer re-reads every target anyway, so keeping the item is the safe side."""
    try:
        if not edit.derived_from or not ConversationLog(store, clock).live_cited(
            ctx, edit.derived_from
        ):
            return True
        if edit.kind is EditKind.TASK_CREATE:
            return False
        if edit.kind in TASK_KINDS:
            found = ObligationService(store).get_obligation(ctx, edit.target)
            if found is None:
                return True
            if edit.kind is EditKind.TASK_STEP_DONE:
                step = next(
                    (
                        s
                        for s in StepService(store).steps(ctx, edit.target)
                        if str(s.step_id) == edit.step_id
                    ),
                    None,
                )
                return step is None or str(step.revision) != edit.step_revision
            return str(found.revision) != edit.revision
        note = next(
            (n for n in OwnerNotes(store, clock).list(ctx) if n.note_id == edit.target), None
        )
        return note is None or note_revision(note) != edit.revision
    except (PaError, sqlite3.Error):
        return False


def _offered_sources(ctx: TrustedContext, store: Store, notes: OwnerNotes, note_id: str) -> int:
    """How many of the owner's own chat messages the note came from, as the clean chat forget
    counts them. A store that cannot be read adds no line; the forget the owner tapped still
    runs."""
    try:
        with store.db.reader() as conn:
            return len(notes.owner_sources(conn, ctx.owner_id, note_id))
    except sqlite3.Error:
        return 0


def apply_edit(
    ctx: TrustedContext,
    store: Store,
    clock: Clock,
    edit: HeldEdit,
    language: str | None = None,
) -> list[str]:
    """Make the held change through the same services the chat tools use, after reading its
    target again. Returns the code-written result lines; raises a typed `PaError` and changes
    nothing when the target is gone or changed, or the change no longer fits its state.

    `derived_from` is the owner's message the change was asked in. A change whose message was
    erased since (`/forget chat`, an erased source) is not made: it rests on text that is gone,
    the same rule that stops a reply built on it from being replayed (`live_cited`). A change
    with no message at all fails closed too: every chat turn stores the owner's message first, so
    an empty `derived_from` cannot be shown to rest on anything that still exists."""
    if not edit.derived_from:
        raise PaError(ErrorCategory.STALE_REVISION, "this change has no message it came from")
    if not ConversationLog(store, clock).live_cited(ctx, edit.derived_from):
        raise PaError(ErrorCategory.STALE_REVISION, "the message this change came from was erased")
    now = clock.now()
    if edit.kind in TASK_KINDS:
        return _apply_task(ctx, store, edit, now, language)
    if edit.kind is EditKind.TASK_CREATE:
        due = TimeWindow.model_validate_json(edit.when)
        created = ObligationService(store).create_owner_authored(
            ctx,
            connection_id=ConnectionId(edit.connection_id),
            chat_id=edit.chat_id,
            message_id=edit.message_id,
            title=edit.text,
            due=due,
            at=from_text(edit.at),
            now=now,
        )
        return [task_added_line(created.obligation.title, created.obligation.due, language)]
    notes = OwnerNotes(store, clock)
    note = _current_note(ctx, notes, edit)
    if edit.kind is EditKind.NOTE_UPDATE:
        change = notes.update(
            ctx,
            note.note_id,
            text=edit.text,
            turn_id=edit.turn_id,
            source=NoteSource.MODEL_FROM_MESSAGE,
            derived_from=edit.derived_from,
        )
        saved: list[str] = [object_line("forgot", g.text, language) for g in change.evicted]
        saved.append(object_line("saved", change.note.text, language))
        return saved
    if edit.kind is EditKind.NOTE_FORGET:
        if not notes.records_forgets(ctx):
            # Personal data is never forgotten without the deletion record: a restored backup
            # would bring the note back. Same refusal as the clean chat forget.
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE,
                "the erasure record could not be opened, so nothing was forgotten; "
                "run john doctor to see why",
            )
        # Read before the forget: the note's derivations go with it. The same record line the
        # clean chat forget writes (H5b), so the two paths tell the owner the same thing.
        offered = _offered_sources(ctx, store, notes, note.note_id)
        gone = notes.forget(ctx, note.note_id, turn_id=edit.turn_id)
        lines: list[str] = [object_line("forgot", gone.text, language)]
        if offered:
            lines.append(source_stays_line(short_id(note.note_id), language))
        return lines
    if edit.kind in (EditKind.NOTE_PIN, EditKind.NOTE_UNPIN):
        pin = notes.pin if edit.kind is EditKind.NOTE_PIN else notes.unpin
        moved = pin(ctx, note.note_id, turn_id=edit.turn_id)
        label_key = "pinned" if edit.kind is EditKind.NOTE_PIN else "unpinned"
        return [object_line(label_key, moved.note.text, language)]
    raise PaError(ErrorCategory.INVALID_INPUT, "unknown kind of change")


# --- the book of pending edits -------------------------------------------------------------------


class ChatEdits:
    """The pending edits, as `SkillUndos` holds the pending undos. One instance is shared by the
    supervisor (which shows the notice) and the tap handler (which redeems the code)."""

    def __init__(self, clock: Clock, *, book: ConfirmationBook[HeldEdit] | None = None) -> None:
        self._book: ConfirmationBook[HeldEdit] = (
            book if book is not None else ConfirmationBook(clock)
        )
        self._clock = clock

    def hold(
        self,
        binding: Binding,
        edit: HeldEdit,
        *,
        digest: str | None = None,
        asked_in: OwnerInterface = OwnerInterface.TELEGRAM,
    ) -> str:
        """Hold `edit` under a fresh code for this chat and return the code, for the buttons.
        `digest` is the edit's own unless a caller pins another (a test of tampering)."""
        return self.hold_item(binding, edit, digest=digest, asked_in=asked_in).code

    def hold_item(
        self,
        binding: Binding,
        edit: HeldEdit,
        *,
        digest: str | None = None,
        asked_in: OwnerInterface = OwnerInterface.TELEGRAM,
        shown: bool = True,
    ) -> Issued:
        """`hold`, returning the item too (its opaque ID, for `discard`). One item per change: the
        subject names the kind and the target, not the digest, so a newer proposal for the same
        target keeps the item's ID with its own digest and the older buttons answer No."""
        pinned = edit.digest() if digest is None else digest
        return self._book.issue(
            binding,
            edit,
            digest=pinned,
            subject=edit_subject(edit),
            asked_in=asked_in,
            turn_id=edit.turn_id,
            shown=shown,
        )

    # --- the item layer: a change decided from any interface (H1b) ---

    def held(self, owner_id: str, now: datetime | None = None) -> tuple[HeldItem[HeldEdit], ...]:
        return self._book.held(owner_id, now)

    def take(
        self, owner_id: str, item_id: str, digest: str, *, decider: str, answer: str = "yes"
    ) -> Redeemed[HeldEdit]:
        return self._book.take(owner_id, item_id, digest, decider=decider, answer=answer)

    def decided(self, owner_id: str, item_id: str) -> Decided | None:
        return self._book.decided(owner_id, item_id)

    def mark_shown(self, owner_id: str, item_id: str, digest: str) -> bool:
        return self._book.mark_shown(owner_id, item_id, digest)

    def discard(self, owner_id: str, item_id: str, digest: str) -> bool:
        return self._book.discard(owner_id, item_id, digest)

    def purge(self, owner_id: str, drop: Callable[[HeldItem[HeldEdit]], bool]) -> int:
        return self._book.purge(owner_id, drop)

    def sweep(self, ctx: TrustedContext, store: Store, clock: Clock) -> int:
        """Drop the held edits that can no longer be applied as shown (`edit_is_stale`): their
        message was erased, or their target is gone or moved. Returns how many went."""
        return self._book.purge(
            ctx.owner_id, lambda item: edit_is_stale(ctx, store, clock, item.payload)
        )

    def answer(
        self,
        ctx: TrustedContext,
        store: Store,
        clock: Clock,
        item_id: str,
        digest: str,
        *,
        decider: str,
        approve: bool,
        language: str | None = None,
    ) -> EditAnswer:
        """Decide one held edit by its item ID from an interface other than the one that asked.
        The item is taken (removed) first, under the book's lock; only then is the target read
        again and the change made, so a fault in between leaves the item gone and nothing changed.
        A No changes nothing and writes the tombstone."""
        try:
            held = self._book.take(
                ctx.owner_id, item_id, digest, decider=decider, answer="yes" if approve else "no"
            )
            if not approve:
                return EditAnswer(not_done(DECLINED_REASON, language), False)
            edit = held.payload
            if held.digest != edit.digest():
                raise PaError(ErrorCategory.PERMISSION_DENIED, "the held change was altered")
            lines = apply_edit(ctx, store, clock, edit, language)
        except PaError as exc:
            log_activity("refused", exc.category.value)
            return EditAnswer(not_done(exc.category.value, language), False)
        return EditAnswer("\n".join(lines), True)

    def confirm(
        self,
        ctx: TrustedContext,
        store: Store,
        clock: Clock,
        binding: Binding,
        code: str,
        *,
        language: str | None = None,
    ) -> EditAnswer:
        """Redeem a code from this chat and make the change it was held for. A wrong, expired,
        other-chat, replayed or altered code, or a target that changed, makes no change and says
        why in fixed words."""
        try:
            held = self._book.redeem(binding, code, count_wrong=False)
            edit = held.payload
            if held.digest != edit.digest():
                raise PaError(ErrorCategory.PERMISSION_DENIED, "the held change was altered")
            lines = apply_edit(ctx, store, clock, edit, language)
        except PaError as exc:
            log_activity("refused", exc.category.value)
            return EditAnswer(not_done(exc.category.value, language), False)
        return EditAnswer("\n".join(lines), True)

    def decline(self, binding: Binding, code: str, *, language: str | None = None) -> EditAnswer:
        """Redeem the code and change nothing."""
        try:
            self._book.redeem(binding, code, count_wrong=False, answer="no")
        except PaError as exc:
            return EditAnswer(not_done(exc.category.value, language), False)
        return EditAnswer(not_done(DECLINED_REASON, language), False)


# --- showing ----------------------------------------------------------------------------------


def edit_notice(edit: HeldEdit, language: str | None = None) -> Styled:
    """`⏳ Needs your OK` and the code-written preview of the change, one printable line."""
    builder = StyledBuilder()
    builder.add(f"{GLYPHS[Marker.WAITING][0]} ")
    builder.add(label("needs_your_ok", language), Mark.STRONG)
    builder.add(f"\n{clean_preview(edit.preview)}")
    return builder.build()


def present_edit(
    ctx: TrustedContext,
    store: Store,
    adapter: OwnerChannelAdapter,
    clock: Clock,
    edits: ChatEdits,
    edit: HeldEdit,
    language: str | None = None,
) -> ConfirmationResult:
    """Send one notice with Yes and No buttons for `edit` to the owner's control chat. The code is
    held first and lives only in the buttons.

    The item stays in the book only when the owner was asked: on every outcome that is not `ASKED`
    it is discarded again, so another interface never lists a change that Telegram said was not
    asked (AD-38 E8). That includes an unexpected exception, which the caller still sees."""
    shown = clean_preview(edit.preview)
    if not shown:
        return _not_done(ErrorCategory.INVALID_INPUT, language)
    if send_hold(adapter) is not None:
        return _not_done(ErrorCategory.KNOWN_NOT_SENT, language)
    now = clock.now()
    owner = str(ctx.owner_id)
    item_id: str | None = None
    held_digest = edit.digest()
    asked = False
    try:
        # Held but not listed: another interface sees it only once its notice is out.
        item = edits.hold_item(Binding(owner, EDIT_CHANNEL, adapter.chat_id), edit, shown=False)
        item_id, code, held_digest = item.item_id, item.code, edit.digest()
        notice = edit_notice(edit, language)
        payload = with_buttons(
            notify_owner_payload(
                ctx.owner_id,
                target=adapter.chat_id,
                text=notice.text,
                template=CONFIRMATION_TEMPLATE,
                format=notice.format(),
            ),
            (
                NoticeButton(ButtonKind.EDIT_YES, EDIT_YES_PREFIX + code),
                NoticeButton(ButtonKind.EDIT_NO, EDIT_NO_PREFIX + code),
            ),
        )
        # One notice per held code: the code is part of the intent, so a second ask for the same
        # change is a second notice with its own live code, never a silent duplicate.
        fresh = hashlib.sha256(f"{edit.digest()}:{code}".encode()).hexdigest()[:24]
        intent = f"chat_edit:{fresh}"
        proposed = ActionService(store).propose(
            ctx,
            payload,
            intent_key=intent,
            now=now,
            target_connection_id=ConnectionId(adapter.connection_id),
        )
        if proposed.state is not ActionState.READY:
            return _not_done(ErrorCategory.AMBIGUOUS, language)
        sent = Outbox(store).dispatch(ctx, proposed.proposal.action_id, adapter, now)
        if sent.outcome is DispatchOutcome.KNOWN_NOT_SENT:
            return _not_done(ErrorCategory.KNOWN_NOT_SENT, language)
        asked = True
        edits.mark_shown(owner, item_id, held_digest)
        return ConfirmationResult(
            ConfirmationStatus.ASKED, needs_confirmation_line(shown, language)
        )
    except PaError as exc:
        return _not_done(exc.category, language)
    finally:
        if not asked and item_id is not None:
            edits.discard(owner, item_id, held_digest)


def prompt_edit(
    ctx: TrustedContext,
    store: Store,
    clock: Clock,
    edit: HeldEdit,
    *,
    prompt: Callable[[str], str],
    interactive: bool,
    language: str = DEFAULT_LANGUAGE,
) -> ConfirmationResult:
    """The terminal's y/N for `edit`. The answer is the owner's own, typed at their computer, so
    no code is needed; without a terminal nothing is asked and nothing changes."""
    if not interactive:
        return ConfirmationResult(
            ConfirmationStatus.NOT_DONE, not_done(NEEDS_CONFIRMATION_REASON, language)
        )
    yes = yes_answers(language)
    try:
        answer = prompt(f"{clean_preview(edit.preview)}\nConfirm? [{yes[0]}/N] ")
    except (EOFError, KeyboardInterrupt):
        answer = ""
    if answer.strip().casefold() not in yes:
        return ConfirmationResult(ConfirmationStatus.DECLINED, not_done(DECLINED_REASON, language))
    try:
        lines = apply_edit(ctx, store, clock, edit, language)
    except PaError as exc:
        return _not_done(exc.category, language)
    return ConfirmationResult(ConfirmationStatus.CONFIRMED, "\n".join(lines))


def _not_done(category: ErrorCategory, language: str | None) -> ConfirmationResult:
    log_activity("refused", category.value)
    return ConfirmationResult(ConfirmationStatus.NOT_DONE, not_done(category.value, language))

"""The owner's memory, as the owner sees it: `john memory` and `/memory` (D11.12, OD-5, OD-6).

Everything John AI remembers about the owner is one list the owner can read, pin, unpin and
forget, including the notes that do not fit in the context pack. The code here is a pure renderer
over `OwnerNotes` (the store), plus the four owner acts that go through it, so the D4.19e manifest
records a forget and D4.19d refuses to unpin a note that has no source message.

What the owner reads is said by the voice (D4.18), not sent as a code listing (OD-6): this module
renders the full listing as the notice, whole entries only, one line per entry with its short ID.
The ID is a handle and the usage figure a number, both exact pieces the voice's structural check
keeps, so a draft that drops or invents an entry is refused and the listing is sent as code
wrote it. `say_listing` does that per chunk. Data stays code-written: `--counts`, the export, the
history and the one-line results of forget, pin and unpin.

Short IDs: the first `SHORT_ID_CHARS` characters of the stored `note_` ID's suffix. The chat
`memory` tool resolves the same form (`resolve_note_ref`), so "forget 3fa2c1d0" works in chat.
"""

from __future__ import annotations

import contextlib
import os
import re
import sqlite3
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from pa.core.clock import OWNER_TIMEZONE, Clock
from pa.core.models import RuntimeMode, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store
from pa.memory.digest import DigestEntry, digest_items
from pa.memory.evidence import require_owner_channel
from pa.memory.note_refs import ENTRY_SEPARATOR, resolve_note_ref, short_id
from pa.memory.notes import CAPS, EVENT_REF_PREFIX, Note, NoteKind, NoteSource, OwnerNotes
from pa.memory.source_labels import (
    SourceLabel,
    label_sources,
    render_sources,
    summarise_sources,
)
from pa.ops.backup import ensure_outside_repository
from pa.ops.deletion_manifest import DeletionManifest
from pa.ops.forget_preview import (
    Held,
    forget_note_checked,
    forget_note_sources_checked,
    preview_forget_note,
    preview_forget_note_sources,
    render_outcome,
    render_preview,
)
from pa.skills.registry import SkillRegistry

__all__ = [
    "CHUNK_CHARS",
    "MEMORY_TEMPLATE",
    "MemoryEntry",
    "MemoryReply",
    "MemoryView",
    "escape_markdown",
    "split_listing",
]

MEMORY_TEMPLATE = "memory"  # the notice kind the voice is asked for
CHUNK_CHARS = 1400  # one message: under the 2,000-character notice payload and the voice's room
_BRUSSELS = ZoneInfo(OWNER_TIMEZONE)
_NOT_FOUND = "Not done: no memory has that ID. /memory lists them."
_EXPORT_FAILED = "the file could not be written; check that the folder exists and can be written to"
_NO_MANIFEST = (
    "Not done: the erasure record could not be opened, so nothing was forgotten. "
    "Run john doctor to see why."
)
_AMBIGUOUS = "Not done: that ID starts more than one memory; write more of it."
_STORE_UNREADABLE = "Not done: the memory could not be read, so nothing was changed."
_NO_SOURCE_LEFT = "Not done: no message of yours that this came from is still stored."
_WAY_OUT = (
    "To forget one, send /memory forget <id> (or tell me in chat); /memory pin <id> keeps "
    "it for good and /memory unpin <id> lets it go again."
)
_EMPTY = (
    "I am not remembering anything about you yet. What you tell me to keep will be listed here."
)


@dataclass(frozen=True, slots=True)
class MemoryReply:
    """What a memory command answers. `listing` marks the full view, which the voice says;
    every other reply is a record line or data and stays as code wrote it."""

    text: str
    refused: bool = False
    listing: bool = False
    # Set when a forget's confirm failed: the text then carries the counts (H5a F3), and the
    # transports send it as it is instead of the category's fixed sentence.
    category: ErrorCategory | None = None


@dataclass(frozen=True, slots=True)
class MemoryEntry:
    note: Note
    from_message: bool  # at least one source message
    sources: tuple[SourceLabel, ...] = ()  # where it came from, labels only (H5a B2)


def _confirm_line(note_id: str) -> str:
    return f"Send /memory forget #{short_id(note_id)} confirm to do it."


def _again_line(note_id: str) -> str:
    return f"Send /memory forget #{short_id(note_id)} confirm again to finish."


def _sources_confirm_line(note_id: str) -> str:
    return f"Send /memory forget #{short_id(note_id)} messages confirm to do it."


def _sources_again_line(note_id: str) -> str:
    return f"Send /memory forget #{short_id(note_id)} messages confirm again to finish."


def _offer_line(note_id: str, count: int) -> str:
    """Points a note forget at the erasure of the owner's own messages it came from. Built here,
    where the short ID is known: `ErasurePreview` carries only the count."""
    return (
        f"It came from {count} of your messages, which stay stored. To see what erasing them "
        f"too reaches, send /memory forget #{short_id(note_id)} messages."
    )


def _no_source_line(note_id: str) -> str:
    return (
        "Not done: this note did not come from a message of yours; "
        f"/memory forget #{short_id(note_id)} confirm forgets it."
    )


def _day(value: datetime) -> str:
    return value.astimezone(_BRUSSELS).date().isoformat()


def _usage(chars: int, kind: NoteKind) -> str:
    cap = CAPS[kind]
    return f"[{round(100 * chars / cap)}% — {chars:,}/{cap:,} chars]"


def _label(entry: MemoryEntry) -> str:
    note = entry.note
    where = render_sources(entry.sources)
    if note.source is NoteSource.OWNER_STATED:
        return f"pinned{ENTRY_SEPARATOR}{where or 'you stated it'}"
    if where:
        return f"{where}, evictable"
    return f"saved {_day(note.created_at)}, evictable"


def escape_markdown(text: str) -> str:
    """`text` as one line of inert Markdown: it cannot start a heading, list, quote, link, image,
    code span, table or HTML, and a bare URL is not linkified. Used for every entry of an export."""
    flat = " ".join(text.split())
    out = re.sub(r"([\\`*_\[\]()<>#!|~&{}])", r"\\\1", flat)
    return out.replace("://", ":\\/\\/")


def split_listing(text: str, limit: int = CHUNK_CHARS) -> list[str]:
    """`text` in pieces of at most `limit` characters, cut only between lines. A line longer than
    `limit` (an entry is at most 300 characters, so none is) would be a piece of its own."""
    pieces: list[str] = []
    current: list[str] = []
    size = 0
    for line in text.split("\n"):
        if current and size + 1 + len(line) > limit:
            pieces.append("\n".join(current))
            current, size = [], 0
        size += len(line) + (1 if current else 0)
        current.append(line)
    if current:
        pieces.append("\n".join(current))
    return pieces


Speak = Callable[[str, str], Awaitable[str | None]]


class MemoryView:
    """Reads and changes the owner's memory for the owner's own channels (CLI and owner chat)."""

    def __init__(
        self,
        store: Store,
        clock: Clock,
        manifest: Callable[[], DeletionManifest | None] | None = None,
        held: Held | None = None,
    ) -> None:
        self._store = store
        self._clock = clock
        self._notes = OwnerNotes(store, clock)
        # How many held confirmations a forget would also take away (AD-38 S12): the confirmation
        # desk's count, passed by the process that has one. None: a forget counts none.
        self._held = held
        # The terminal opens its store without the deletion manifest; `manifest` opens it when a
        # forget needs it (and only then), so a forget is always recorded (D4.19e).
        self._manifest = manifest

    # --- commands -------------------------------------------------------------------------

    def handle(self, ctx: TrustedContext, action: str, argument: str) -> MemoryReply:
        """Answer one parsed `/memory` command (`action` is the router's `MemoryAction` value)."""
        require_owner_channel(ctx)
        match action:
            case "show":
                return MemoryReply(self.render(ctx), listing=True)
            case "forget" | "forget_confirm" | "pin" | "unpin":
                return self._act(ctx, action, argument)
            case "forget_sources" | "forget_sources_confirm":
                return self._act_sources(ctx, action, argument)
        raise PaError(ErrorCategory.INVALID_INPUT, "not a memory command")

    def _act(self, ctx: TrustedContext, action: str, ref: str) -> MemoryReply:
        turn = f"memory_view:{ctx.channel.value}"
        try:
            note_id = resolve_note_ref([n.note_id for n in self._notes.list(ctx)], ref)
            if action == "forget":
                # Step one changes nothing: not a row, and not the deletion record either, which
                # `_manifest_ready` would attach to the store. The confirm opens it.
                confirm = _confirm_line(note_id)
                preview = preview_forget_note(
                    self._store,
                    ctx,
                    self._notes,
                    note_id,
                    held=self._held,
                    confirm=confirm,
                    offer=lambda n: _offer_line(note_id, n),
                )
                offer = _offer_line(note_id, preview.sources_offered)
                return MemoryReply(
                    render_preview(
                        preview, confirm, offer=offer if preview.sources_offered else None
                    )
                )
            if action == "forget_confirm":
                if not self._manifest_ready(ctx):
                    return MemoryReply(_NO_MANIFEST, refused=True)
                confirm, again = _confirm_line(note_id), _again_line(note_id)
                outcome = forget_note_checked(
                    self._store,
                    ctx,
                    self._notes,
                    note_id,
                    turn_id=turn,
                    held=self._held,
                    confirm=confirm,
                    again=again,
                    offer=lambda n: _offer_line(note_id, n),
                )
                offered = outcome.preview.sources_offered
                return MemoryReply(
                    render_outcome(
                        outcome, again, offer=_offer_line(note_id, offered) if offered else None
                    ),
                    refused=outcome.failure is not None,
                    category=outcome.failure,
                )
            if action == "pin":
                changed = self._notes.pin(ctx, note_id, turn_id=turn)
                word = "Already pinned" if changed.unchanged else "Pinned"
            else:
                changed = self._notes.unpin(ctx, note_id, turn_id=turn)
                word = "Already not pinned" if changed.unchanged else "Unpinned"
            return MemoryReply(f"{word}: #{short_id(note_id)}.")
        except PaError as exc:
            if exc.category is ErrorCategory.AMBIGUOUS:
                return MemoryReply(_AMBIGUOUS, refused=True)
            if (
                exc.category is ErrorCategory.INVALID_INPUT
                and exc.failure.message == "unknown note"
            ):
                return MemoryReply(_NOT_FOUND, refused=True)
            if exc.category in (ErrorCategory.INVALID_INPUT, ErrorCategory.PERMISSION_DENIED):
                # The sentences of `OwnerNotes` are fixed text that never holds a note.
                return MemoryReply(f"Not done: {exc.failure.message}.", refused=True)
            raise

    def _act_sources(self, ctx: TrustedContext, action: str, ref: str) -> MemoryReply:
        """`/memory forget <id> messages [confirm]` (H5b): the same note, and the owner's own
        messages it came from. The ID is resolved among the current notes and the forgotten ones,
        so the line a note-only forget (or the chat tool) printed still works afterwards. The
        preview changes nothing and opens no record; the confirm opens it first."""
        turn = f"memory_view:{ctx.channel.value}"
        try:
            try:
                current = [n.note_id for n in self._notes.list(ctx)]
                gone = [n for n in self._notes.forgotten_with_sources(ctx) if n not in current]
            except sqlite3.Error:
                return MemoryReply(
                    _STORE_UNREADABLE, refused=True, category=ErrorCategory.SOURCE_UNAVAILABLE
                )
            note_id = resolve_note_ref([*current, *gone], ref)
            is_current = note_id in current
            confirm, again = _sources_confirm_line(note_id), _sources_again_line(note_id)
            if action == "forget_sources":
                preview = preview_forget_note_sources(
                    self._store, ctx, self._notes, note_id, held=self._held, confirm=confirm
                )
                if preview.sources_offered == 0:
                    text = _no_source_line(note_id) if is_current else _NO_SOURCE_LEFT
                    return MemoryReply(text, refused=True)
                return MemoryReply(render_preview(preview, confirm))
            if not self._manifest_ready(ctx):
                return MemoryReply(_NO_MANIFEST, refused=True)
            if is_current:
                with self._store.db.reader() as conn:
                    offered = self._notes.owner_sources(conn, ctx.owner_id, note_id)
                if not offered:
                    return MemoryReply(_no_source_line(note_id), refused=True)
            outcome = forget_note_sources_checked(
                self._store,
                ctx,
                self._notes,
                note_id,
                turn_id=turn,
                held=self._held,
                confirm=confirm,
                again=again,
            )
            return MemoryReply(
                render_outcome(outcome, again),
                refused=outcome.failure is not None,
                category=outcome.failure,
            )
        except PaError as exc:
            if exc.category is ErrorCategory.AMBIGUOUS:
                return MemoryReply(_AMBIGUOUS, refused=True)
            if (
                exc.category is ErrorCategory.INVALID_INPUT
                and exc.failure.message == "unknown note"
            ):
                return MemoryReply(_NOT_FOUND, refused=True)
            if exc.category in (ErrorCategory.INVALID_INPUT, ErrorCategory.PERMISSION_DENIED):
                return MemoryReply(f"Not done: {exc.failure.message}.", refused=True)
            raise

    def _manifest_ready(self, ctx: TrustedContext) -> bool:
        """True when a forget will be recorded in the deletion manifest. Personal data is never
        forgotten without that record: a restored backup would bring the note back."""
        if self._store.deletion_manifest is None and self._manifest is not None:
            opened = self._manifest()
            if opened is not None:
                # As `reapply_deletions` does: without the directory an event erased from here
                # would get no principal-twin lines.
                opened.attach_directory(self._store.connections.identity_of)
            self._store.deletion_manifest = opened
        return self._store.deletion_manifest is not None or ctx.mode is not RuntimeMode.PERSONAL

    # --- reads ----------------------------------------------------------------------------

    def _entries(self, ctx: TrustedContext) -> list[MemoryEntry]:
        notes = self._notes.list(ctx)
        refs = {n.note_id: self._notes.sources_of(ctx, n.note_id) for n in notes}
        labels = label_sources(self._store, ctx, {r for rs in refs.values() for r in rs})
        return [
            MemoryEntry(n, bool(refs[n.note_id]), tuple(labels[r] for r in refs[n.note_id]))
            for n in notes
        ]

    def entries(self, ctx: TrustedContext) -> tuple[MemoryEntry, ...]:
        """The entries `render` lists, for a reader that draws them itself (the app). A read
        only; it changes nothing `john memory` shows."""
        require_owner_channel(ctx)
        return tuple(self._entries(ctx))

    def render(self, ctx: TrustedContext) -> str:
        """The full listing, code-written: both lists with usage, then what lives beside them."""
        require_owner_channel(ctx)
        entries = self._entries(ctx)
        if not entries:
            return _EMPTY
        lines: list[str] = []
        for kind, title in ((NoteKind.PROFILE, "About you"), (NoteKind.NOTE, "Notes")):
            chosen = [e for e in entries if e.note.kind is kind]
            if not chosen:
                continue
            used = sum(len(e.note.text) for e in chosen)
            lines.append(f"{title} {_usage(used, kind)}")
            lines += [
                ENTRY_SEPARATOR.join((f"#{short_id(e.note.note_id)}", _label(e), e.note.text))
                for e in chosen
            ]
        lines += self._beside(ctx)
        lines.append(_WAY_OUT)
        return "\n".join(lines)

    def _beside(self, ctx: TrustedContext) -> list[str]:
        """The digest, the skills and the history, as counts and names (never digest text)."""
        lines: list[str] = []
        items = digest_items(self._store, ctx, limit=500)
        if items:
            labels = self._digest_labels(ctx, items)
            parts = []
            for kind in sorted({d.kind.value for d in items}):
                of_kind = [d for d in items if d.kind.value == kind]
                summary = summarise_sources(
                    [labels[f"{EVENT_REF_PREFIX}{e}"] for d in of_kind for e in d.derived_from]
                )
                parts.append(f"{kind} {len(of_kind)}, {summary.text()}")
            lines.append(f"Read from your chats: {len(items)} lines ({'; '.join(parts)}).")
        skills = SkillRegistry(self._store, self._clock).chat_skills(ctx)
        if skills:
            named = ", ".join(f"{s.name} {'on' if s.enabled else 'off'}" for s in skills)
            lines.append(f"Skills I wrote: {named}.")
        history = self._notes.history(ctx)
        if history:
            lines.append(f"History: {len(history)} changes kept.")
        return lines

    def _digest_labels(
        self, ctx: TrustedContext, items: Sequence[DigestEntry]
    ) -> dict[str, SourceLabel]:
        return label_sources(
            self._store, ctx, {f"{EVENT_REF_PREFIX}{e}" for d in items for e in d.derived_from}
        )

    def counts(self, ctx: TrustedContext) -> str:
        """Numbers only: no note, key, skill name or digest text."""
        require_owner_channel(ctx)
        entries = self._entries(ctx)
        rows = {
            kind: [e for e in entries if e.note.kind is kind]
            for kind in (NoteKind.PROFILE, NoteKind.NOTE)
        }
        digest = len(digest_items(self._store, ctx, limit=500))
        skills = len(SkillRegistry(self._store, self._clock).chat_skills(ctx))
        history = Counter(r.op for r in self._notes.history(ctx))
        lines = []
        for kind, chosen in rows.items():
            pinned = sum(e.note.source is NoteSource.OWNER_STATED for e in chosen)
            used = sum(len(e.note.text) for e in chosen)
            lines.append(
                f"{kind.value}: {len(chosen)} entries, {pinned} pinned, {used}/{CAPS[kind]} chars"
            )
        lines.append(f"digest lines: {digest}")
        lines.append(f"chat skills: {skills}")
        lines.append(
            "history rows: " + (", ".join(f"{op} {n}" for op, n in sorted(history.items())) or "0")
        )
        return "\n".join(lines)

    def history(self, ctx: TrustedContext) -> str:
        """The change log by ID, operation and day: never the text (a forget scrubs it)."""
        require_owner_channel(ctx)
        rows = self._notes.history(ctx)
        if not rows:
            return "No changes recorded yet."
        return "\n".join(
            f"{_day(r.at)} · {r.op} · {r.kind.value} · #{short_id(r.note_id)}" for r in rows
        )

    # --- export ---------------------------------------------------------------------------

    def export(self, ctx: TrustedContext, out: Path) -> str:
        """Write the memory as Markdown to `out` (terminal only). Refused inside a git working
        tree and over an existing file. The file is a personal copy outside erasure."""
        target = ensure_outside_repository(out.expanduser().parent) / out.name
        text = self.markdown(ctx)
        # Created owner-only and exclusively (never over a file that appeared meanwhile); mode is
        # a no-op on Windows, where the folder's ACL applies. A failed write leaves no part of
        # the file behind, and no error text from the system (it names paths) reaches the owner.
        try:
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            raise PaError(
                ErrorCategory.INVALID_INPUT, "that file exists; choose a new name"
            ) from None
        except OSError:
            raise PaError(ErrorCategory.INVALID_INPUT, _EXPORT_FAILED) from None
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
        except OSError:
            with contextlib.suppress(OSError):
                target.unlink()
            raise PaError(ErrorCategory.INVALID_INPUT, _EXPORT_FAILED) from None
        return f"Exported {len(self._entries(ctx))} memories to {target}"

    def markdown(self, ctx: TrustedContext) -> str:
        """The export's Markdown, for a file (`export`) or the app's download (AD-40). The text is a
        personal copy outside erasure, and says so in its header."""
        require_owner_channel(ctx)
        entries = self._entries(ctx)
        out = [
            "# John AI memory export",
            "",
            f"> A personal copy of what John AI remembered on {_day(self._clock.now())}. It is "
            "outside John AI's erasure: forgetting or erasing something in John AI does not "
            "change this file. Keep it private and delete it when you no longer need it.",
            "",
        ]
        for kind, title in ((NoteKind.PROFILE, "Profile"), (NoteKind.NOTE, "Notes")):
            out += [f"## {title}", ""]
            chosen = [e for e in entries if e.note.kind is kind]
            out += [
                f"- `{short_id(e.note.note_id)}` ({escape_markdown(_label(e))}) "
                f"{escape_markdown(e.note.text)}"
                for e in chosen
            ] or ["_none_"]
            out.append("")
        # A heading the john.md importer (`## Remember`, `## About me`) never reads: what other
        # people's chats said is not the owner's own statement.
        out += ["## Read from your chats (never imported)", ""]
        digest = digest_items(self._store, ctx, limit=500)
        labels = self._digest_labels(ctx, digest)

        def where(d: DigestEntry) -> str:
            sources = [labels[f"{EVENT_REF_PREFIX}{e}"] for e in d.derived_from]
            return escape_markdown(render_sources(sources) or "from sources that are gone")

        out += [f"- {d.kind.value}: {escape_markdown(d.text)} ({where(d)})" for d in digest] or [
            "_none_"
        ]
        out.append("")
        return "\n".join(out)


async def say_listing(listing: str, speak: Speak) -> tuple[str, int]:
    """The listing said chunk by chunk through `speak(chunk, kind)`, which returns the voice's
    checked text or None. Returns `(text, fallbacks)`: a chunk the voice could not say is the
    code listing as it was (counted), so no entry is ever lost to a draft."""
    said: list[str] = []
    fallbacks = 0
    for chunk in split_listing(listing):
        spoken = await speak(chunk, MEMORY_TEMPLATE)
        if spoken is None or not spoken.strip():
            fallbacks += 1
            said.append(chunk)
        else:
            said.append(spoken)
    return "\n".join(said), fallbacks

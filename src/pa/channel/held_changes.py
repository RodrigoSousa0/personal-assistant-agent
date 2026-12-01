"""The confirmation desk: the one place that lists and decides every held change (AD-38 R5.2, R5.3).

A held change is a task or note edit, a calendar write, a trusted-site change, a source
disconnect, a workflow switch-on or a skill undo. Each is bound to the owner and to the exact
change (its digest), listed once for every interface and decided once from any interface that can
show it. The desk lives outside `pa.appserver` because it writes: it takes an item out of its book
(or decides its stored action) and applies the change through the owner's own services, the same
ones the Telegram taps use.

Rules this module keeps, each covered by a test:

* the digest the desk decides on is the client's, never the item's current one, so a stale view
  gets `stale` and the item stays;
* a `code` kind (a site, a disconnect, a workflow) needs a proof that a typed app code was spent
  (`ProofVia.CODE`); a tap proof never decides one. A `tap` kind (an edit, a calendar write, a
  skill undo) needs no code (a calendar Yes still carries a `ProofVia.TAP` proof, which
  `pa.appserver.codes` alone builds);
* a book item is removed before it is applied. Whatever fails after that (a typed error, an
  unexpected one) is answered as "nothing was applied" and never as a success; the tombstone of a
  Yes means *decided*, not *applied*;
* a calendar write is decided by `ApprovalService.answer_confirmation_here`, in one transaction;
  nothing here dispatches or calls a provider;
* every decision of a book item writes one content-free activity line;
* `sweep` drops what can no longer be applied as shown (an erased message, a moved target, a
  turn that is gone, a connection that is gone) and tells its listeners which IDs went, so the app
  codes of those subjects go too.

Nothing here reads the owner's words to decide anything: kinds come from types, digests and IDs are
compared in constant time.
"""

from __future__ import annotations

import hmac
import sqlite3
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from types import MappingProxyType
from typing import Any

from pa.action_workflows.held import ActionWorkflowOffer, ActionWorkflowUndo
from pa.action_workflows.lifecycle import StoreLifecycle
from pa.action_workflows.memory import AwfIndex
from pa.action_workflows.store import SqliteActionWorkflowStore
from pa.actions.approvals import ApprovalService, InterfaceCodeProof, InterfaceRefusal, ProofVia
from pa.actions.proposals import StoredAction, action_from_row
from pa.channel.action_workflow_notices import undo_action_workflow
from pa.channel.action_workflow_parts import awf_on_parts, awf_undo_parts
from pa.channel.card_parts import (
    AccountLabel,
    Origin,
    Part,
    Quoted,
    ValueSource,
    action_parts,
    command_parts,
    edit_parts,
    fixed_part,
    quoted_part,
    site_parts,
    skill_undo_parts,
    source_disconnect_parts,
    workflow_on_parts,
)
from pa.channel.edit_confirm import TASK_KINDS, EditKind, HeldEdit, apply_edit, edit_is_stale
from pa.channel.held_commands import CommandHolds, HeldCommand, HeldCommandKind
from pa.channel.result_lines import DECLINED_REASON, not_done, object_line
from pa.channel.skill_confirm import SkillUndos
from pa.channel.tools_commands import ReplyShape, ToolsService
from pa.core.action_workflows import ActionWorkflowState, ActivationVia
from pa.core.clock import Clock
from pa.core.ids import ConnectionId, OwnerId
from pa.core.models import (
    ApprovalMode,
    ApprovalReceipt,
    ConnectionState,
    Obligation,
    OwnerInterface,
    TrustedChannel,
    TrustedContext,
    is_owner_authored,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store
from pa.memory.conversation import APP_CHAT_ID, CLI_CHAT_ID, ConversationLog, interface_of
from pa.memory.note_refs import resolve_note_ref
from pa.memory.notes import NoteSource, OwnerNotes
from pa.obligations.service import ObligationService
from pa.ops.forget_preview import ErasureScope, ScopeKind
from pa.ops.logging import log_activity
from pa.ops.source_admin import DisconnectRequest
from pa.skills.listing import SkillListing
from pa.skills.registry import SkillRegistry
from pa.web.commands import SitesCaller, SitesService
from pa.web.confirm import HeldItem

APPROVED_LINE = "Approved; it goes out on the next pass."
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_SKILL_UNDO_TURN = "confirm:undo"
_SWITCHABLE = frozenset(
    {ActionWorkflowState.CHECKED, ActionWorkflowState.OFF, ActionWorkflowState.STALE}
)
_REMOVE_LABELS = {
    "en": "Remove from trusted sites, and erase what was read from it: ",
    "pt": "Remover dos sites de confiança e apagar o que foi lido dele: ",
}
_ACCOUNT_OF_KEY: Mapping[str, AccountLabel] = MappingProxyType(
    {
        "gmail": AccountLabel.GMAIL,
        "calendar": AccountLabel.GOOGLE_CALENDAR,
        "whatsapp": AccountLabel.WHATSAPP,
    }
)


class ConfirmationKind(StrEnum):
    EDIT = "edit"
    CALENDAR = "calendar"
    SITE = "site"
    WORKFLOW_ON = "workflow_on"
    SOURCE_DISCONNECT = "source_disconnect"
    SKILL_UNDO = "skill_undo"
    COMMAND = "command"


class ConfirmWith(StrEnum):
    TAP = "tap"
    CODE = "code"


# Set by the server from the kind, never by a request. A change that widens what John AI reaches
# or erases something needs the typed app code (S2); the rest are one tap.
CONFIRM_WITH: Mapping[ConfirmationKind, ConfirmWith] = MappingProxyType(
    {
        ConfirmationKind.EDIT: ConfirmWith.TAP,
        ConfirmationKind.CALENDAR: ConfirmWith.TAP,
        ConfirmationKind.SKILL_UNDO: ConfirmWith.TAP,
        ConfirmationKind.SITE: ConfirmWith.CODE,
        ConfirmationKind.WORKFLOW_ON: ConfirmWith.CODE,
        ConfirmationKind.SOURCE_DISCONNECT: ConfirmWith.CODE,
        ConfirmationKind.COMMAND: ConfirmWith.CODE,
    }
)


class Outcome(StrEnum):
    DONE = "done"  # a held change was applied
    APPROVED = "approved"  # a calendar write was approved; it goes out through the action path
    DECLINED = "declined"  # nothing changed


class Refusal(StrEnum):
    """Why a decision changed nothing, or was not applied: a typed value, never an empty success."""

    UNKNOWN = "unknown"
    ALREADY_DECIDED = "already_decided"
    EXPIRED = "expired"
    STALE = "stale"
    NEEDS_CODE = "needs_code"
    TAP_ITEM = "tap_item"
    NOT_APPLIED = "not_applied"
    RECOVERY_HOLD = "recovery_hold"


class LookupState(StrEnum):
    LIVE = "live"
    DECIDED = "decided"
    EXPIRED = "expired"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class Lookup:
    """What the desk knows about one item ID, without changing anything. A decided item names its
    decider and answer only when its tombstone lives in memory."""

    state: LookupState
    kind: ConfirmationKind | None = None
    confirm_with: ConfirmWith | None = None
    digest: str = ""
    expires_at: datetime | None = None
    decider: str = ""
    answer: str = ""


@dataclass(frozen=True, slots=True)
class HeldRow:
    id: str
    kind: ConfirmationKind
    confirm_with: ConfirmWith
    asked_in: OwnerInterface
    turn_id: str | None
    task_id: str | None
    preview: tuple[Part, ...]
    digest: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class Answered:
    outcome: Outcome
    line: str


@dataclass(frozen=True, slots=True)
class CommandApplied:
    """What running a held command said: its reply, or the category it was refused with."""

    text: str
    category: str | None = None


# Runs a held command exactly as its line would have run, through the one command channel (H1c).
CommandApplier = Callable[[TrustedContext, HeldCommand, OwnerInterface, str | None], CommandApplied]


@dataclass(frozen=True, slots=True)
class _Book:
    """One in-memory book, through the service that owns it."""

    kind: ConfirmationKind
    held: Callable[[str, datetime | None], tuple[HeldItem[Any], ...]]
    decided: Callable[[str, str], Any]
    purge: Callable[[str, Callable[[HeldItem[Any]], bool]], int]


def _same(left: str, right: str) -> bool:
    return hmac.compare_digest(left.encode(), right.encode())


def _parse_turn(turn_id: str) -> int | None:
    head, _, digits = turn_id.partition("_")
    if head != "turn" or not 1 <= len(digits) <= 18 or not digits.isascii() or not digits.isdigit():
        return None
    return int(digits)


class ConfirmationDesk:
    def __init__(
        self,
        store: Store,
        clock: Clock,
        owner: OwnerId,
        *,
        skill_undos: SkillUndos,
        sites: SitesService,
        tools: ToolsService,
        commands: CommandHolds | None = None,
    ) -> None:
        self._store = store
        self._clock = clock
        self._owner = str(owner)
        self._undos = skill_undos
        self._edits = skill_undos.edits
        self._workflows = skill_undos.workflows
        self._sites = sites
        self._tools = tools
        self._commands = commands if commands is not None else CommandHolds(clock)
        self._apply_command: CommandApplier | None = None
        self._approvals = ApprovalService(store)
        self._listeners: list[Callable[[tuple[str, ...]], object]] = []
        self._lock = threading.Lock()
        self._books: tuple[_Book, ...] = (
            _Book(
                ConfirmationKind.EDIT,
                self._edits.held,
                self._edits.decided,
                self._edits.purge,
            ),
            _Book(
                ConfirmationKind.SITE,
                self._sites.held_items,
                self._sites.decided_item,
                self._sites.purge_items,
            ),
            _Book(
                ConfirmationKind.SOURCE_DISCONNECT,
                self._tools.held,
                self._tools.actions.decided,
                self._tools.actions.purge,
            ),
            _Book(
                ConfirmationKind.SKILL_UNDO,
                self._undos.held,
                self._undos.decided,
                self._undos.purge,
            ),
            _Book(
                ConfirmationKind.WORKFLOW_ON,
                self._workflows.held,
                self._workflows.decided,
                self._workflows.purge,
            ),
            _Book(
                ConfirmationKind.COMMAND,
                self._commands.held,
                self._commands.decided,
                self._commands.purge,
            ),
        )

    @property
    def commands(self) -> CommandHolds:
        """The book of held commands, which the command runner holds into."""
        return self._commands

    @property
    def sites(self) -> SitesService:
        return self._sites

    @property
    def tools(self) -> ToolsService:
        return self._tools

    def set_command_applier(self, applier: CommandApplier) -> None:
        """The one function that runs a held command once the owner has approved it."""
        self._apply_command = applier

    # --- who hears about dropped subjects --------------------------------------------------

    def add_listener(self, listener: Callable[[tuple[str, ...]], object]) -> None:
        """`listener(ids)` is called with the IDs of items that left (a decision anywhere, a
        sweep, an erasure), so the app codes bound to them can go too."""
        with self._lock:
            self._listeners.append(listener)

    def _announce(self, ids: tuple[str, ...]) -> None:
        if not ids:
            return
        with self._lock:
            listeners = tuple(self._listeners)
        for listener in listeners:
            listener(ids)

    # --- looking ---------------------------------------------------------------------------

    def lookup(self, ctx: TrustedContext, item_id: str, now: datetime) -> Lookup:
        """Is `item_id` a live item of this owner, a decided one, an expired one or unknown? The
        tombstone is checked first, so "already decided" is never answered as "unknown". An ID of
        an action that is not a `confirm_token` one is unknown here (mode separation)."""
        owner = str(ctx.owner_id)
        for book in self._books:
            decided = book.decided(owner, item_id)
            if decided is not None:
                return Lookup(
                    LookupState.DECIDED,
                    book.kind,
                    decider=decided.decider,
                    answer=decided.answer,
                )
            # Items that ran out and are not yet swept still count as theirs: "expired", not
            # "unknown". Listing from the epoch keeps them; `expires_at` decides.
            for item in book.held(owner, _EPOCH):
                if hmac.compare_digest(item.item_id.encode(), item_id.encode()):
                    if item.expires_at <= now:
                        return Lookup(LookupState.EXPIRED, book.kind, expires_at=item.expires_at)
                    return Lookup(
                        LookupState.LIVE,
                        book.kind,
                        CONFIRM_WITH[book.kind],
                        item.digest,
                        item.expires_at,
                    )
        return self._lookup_calendar(ctx, item_id, now)

    def _lookup_calendar(self, ctx: TrustedContext, item_id: str, now: datetime) -> Lookup:
        with self._store.db.reader() as conn:
            row = conn.execute(
                "SELECT * FROM actions WHERE owner_id = ? AND action_id = ? AND approval_mode = ?",
                (ctx.owner_id, item_id, ApprovalMode.CONFIRM_TOKEN.value),
            ).fetchone()
            if row is None:
                return Lookup(LookupState.UNKNOWN)
            action = action_from_row(row)
            decided = conn.execute(
                "SELECT 1 FROM approval_decisions WHERE owner_id = ? AND action_id = ?",
                (ctx.owner_id, item_id),
            ).fetchone()
        kind = ConfirmationKind.CALENDAR
        if action.redacted:
            return Lookup(LookupState.UNKNOWN)
        if decided is not None:
            return Lookup(LookupState.DECIDED, kind)
        if action.state.value == "expired" or (
            action.state.value == "awaiting_approval" and now >= action.expires_at
        ):
            return Lookup(LookupState.EXPIRED, kind, expires_at=action.expires_at)
        if action.state.value != "awaiting_approval":
            return Lookup(LookupState.DECIDED, kind)
        return Lookup(
            LookupState.LIVE, kind, ConfirmWith.TAP, action.payload_hash, action.expires_at
        )

    def for_code(
        self, ctx: TrustedContext, item_id: str, digest: str, now: datetime
    ) -> Lookup | Refusal:
        """The checks before a code is minted: the item is live, its digest is the client's, and
        it is confirmed with a code. Changes nothing."""
        found = self.lookup(ctx, item_id, now)
        match found.state:
            case LookupState.UNKNOWN:
                return Refusal.UNKNOWN
            case LookupState.DECIDED:
                return Refusal.ALREADY_DECIDED
            case LookupState.EXPIRED:
                return Refusal.EXPIRED
            case LookupState.LIVE:
                pass
        if not _same(found.digest, digest):
            return Refusal.STALE
        if found.confirm_with is not ConfirmWith.CODE:
            return Refusal.TAP_ITEM
        return found

    # --- listing ---------------------------------------------------------------------------

    def items(self, ctx: TrustedContext, now: datetime) -> tuple[HeldRow, ...]:
        """Every live item of the owner, after a sweep: never a code, a hash of a code or a
        nonce. An item that cannot be rendered (its target is gone) is left out, not guessed."""
        self.sweep(ctx, now)
        owner = str(ctx.owner_id)
        rows: list[HeldRow] = []
        for book in self._books:
            for item in book.held(owner, now):
                try:
                    rows.append(self._row(ctx, book.kind, item))
                except PaError:
                    continue
        rows.extend(self._calendar_rows(ctx, now))
        return tuple(rows)

    def _row(self, ctx: TrustedContext, kind: ConfirmationKind, item: HeldItem[Any]) -> HeldRow:
        parts, task_id = self._preview(ctx, kind, item)
        return HeldRow(
            id=item.item_id,
            kind=kind,
            confirm_with=CONFIRM_WITH[kind],
            asked_in=item.asked_in,
            turn_id=item.turn_id or None,
            task_id=task_id,
            preview=tuple(parts),
            digest=item.digest,
            expires_at=item.expires_at,
        )

    def _preview(
        self, ctx: TrustedContext, kind: ConfirmationKind, item: HeldItem[Any]
    ) -> tuple[list[Part], str | None]:
        match kind:
            case ConfirmationKind.EDIT:
                return self._edit_preview(ctx, item.payload)
            case ConfirmationKind.SITE:
                return self._site_preview(item), None
            case ConfirmationKind.SOURCE_DISCONNECT:
                request: DisconnectRequest = item.payload
                account = _ACCOUNT_OF_KEY.get(request.key)
                if account is None:
                    raise PaError(ErrorCategory.INVALID_INPUT, "the account has no label")
                return source_disconnect_parts(account), None
            case ConfirmationKind.SKILL_UNDO:
                if isinstance(item.payload, ActionWorkflowUndo):
                    return self._awf_preview(ctx, item.payload), None
                return skill_undo_parts(item.payload.name), None
            case ConfirmationKind.WORKFLOW_ON:
                if isinstance(item.payload, ActionWorkflowOffer):
                    return self._awf_preview(ctx, item.payload), None
                return self._workflow_preview(ctx, item.payload), None
            case ConfirmationKind.COMMAND:
                command: HeldCommand = item.payload
                return command_parts(command.kind.value, command.argument), None
            case ConfirmationKind.CALENDAR:
                raise PaError(ErrorCategory.INVALID_INPUT, "a calendar item is not a book item")

    def _edit_preview(self, ctx: TrustedContext, edit: HeldEdit) -> tuple[list[Part], str | None]:
        subject: Quoted | None = None
        task_id: str | None = None
        if edit.kind in TASK_KINDS:
            found: Obligation | None = ObligationService(self._store).get_obligation(
                ctx, edit.target
            )
            if found is None:
                raise PaError(ErrorCategory.STALE_REVISION, "that task no longer exists")
            # A task from a message carries another person's words; one the owner asked for was
            # written into its title by a model.
            origin = Origin.MODEL if is_owner_authored(found) else Origin.THIRD_PARTY
            subject = Quoted(found.title, origin)
            task_id = str(found.obligation_id)
        elif edit.kind is not EditKind.TASK_CREATE:
            notes = OwnerNotes(self._store, self._clock).list(ctx)
            note = next((n for n in notes if n.note_id == edit.target), None)
            if note is None:
                raise PaError(ErrorCategory.STALE_REVISION, "that note no longer exists")
            note_origin = (
                Origin.THIRD_PARTY if note.source is NoteSource.CHAT_DIGEST else Origin.MODEL
            )
            subject = Quoted(note.text, note_origin)
        return edit_parts(edit, subject=subject, text_origin=Origin.MODEL), task_id

    @staticmethod
    def _site_preview(item: HeldItem[Any]) -> list[Part]:
        pending = item.payload
        # A host a chat turn wrote (it has a turn) is a model's; one typed in `/sites add` is the
        # owner's. No turn means no model touched it.
        source = ValueSource.CHAT_SITE_HOST if item.turn_id else ValueSource.COMMAND_ARGUMENT
        if pending.action.value == "add" and pending.target is not None:
            target = pending.target
            return site_parts(
                host=pending.host,
                host_source=source,
                scheme=target.scheme,
                start_path=target.start_path,
                prefixes=target.prefixes,
                refresh_hours=pending.refresh_hours,
            )
        origin = Origin.MODEL if item.turn_id else Origin.OWNER
        return [fixed_part(_REMOVE_LABELS["en"]), quoted_part(pending.host, origin)]

    def _awf_preview(
        self, ctx: TrustedContext, held: ActionWorkflowUndo | ActionWorkflowOffer
    ) -> list[Part]:
        """An action workflow's item, shown only while the stored version is exactly the one
        the owner was offered; otherwise the item is left out (`stale_revision`)."""
        stored = self._awf_store().get(ctx, held.workflow_id, held.version)
        if stored is None or stored.payload_hash != held.content_hash:
            raise PaError(ErrorCategory.STALE_REVISION, "the workflow is not as shown")
        if isinstance(held, ActionWorkflowUndo):
            return awf_undo_parts(stored.workflow.name)
        return awf_on_parts(stored)

    def _awf_store(self) -> SqliteActionWorkflowStore:
        return SqliteActionWorkflowStore(self._store, self._clock)

    def _workflow_preview(self, ctx: TrustedContext, offer: Any) -> list[Part]:
        stored = SkillRegistry(self._store, self._clock).get_version(ctx, offer.name, offer.version)
        if stored is None or stored.body is None or stored.content_hash != offer.content_hash:
            raise PaError(ErrorCategory.STALE_REVISION, "the workflow is not as shown")
        manifest = stored.manifest
        goal = manifest.personalization.goal if manifest.personalization else manifest.description
        steps = [line for line in stored.body.strip().splitlines() if line.strip()]
        try:
            version = int(manifest.version)
        except ValueError as exc:
            raise PaError(ErrorCategory.INVALID_INPUT, "the version has no number") from exc
        return workflow_on_parts(name=manifest.name, version=version, goal=goal, steps=steps)

    def _calendar_rows(self, ctx: TrustedContext, now: datetime) -> list[HeldRow]:
        with self._store.db.reader() as conn:
            found = conn.execute(
                "SELECT * FROM actions WHERE owner_id = ? AND approval_mode = ?"
                " AND state = 'awaiting_approval' AND redacted = 0"
                " AND NOT EXISTS (SELECT 1 FROM approval_decisions d"
                " WHERE d.owner_id = actions.owner_id AND d.action_id = actions.action_id)"
                " ORDER BY created_at",
                (ctx.owner_id, ApprovalMode.CONFIRM_TOKEN.value),
            ).fetchall()
        rows: list[HeldRow] = []
        for record in found:
            action = action_from_row(record)
            if action.expires_at <= now:
                continue
            try:
                parts = self._action_preview(action)
            except (PaError, ValueError):
                continue
            task = action.task_ref or (
                None if action.obligation_id is None else str(action.obligation_id)
            )
            rows.append(
                HeldRow(
                    id=str(action.action_id),
                    kind=ConfirmationKind.CALENDAR,
                    confirm_with=ConfirmWith.TAP,
                    asked_in=self._asked_in(ctx, action),
                    turn_id=action.turn_id,
                    task_id=task,
                    preview=tuple(parts),
                    digest=action.payload_hash,
                    expires_at=action.expires_at,
                )
            )
        return rows

    @staticmethod
    def _action_preview(action: StoredAction) -> list[Part]:
        payload = action.payload
        if payload is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "the action has no payload")
        # A calendar confirmation exists only for a turn that read third-party text, or for the
        # delete of an event with guests (policy revision 3). A created or moved event's title is a
        # model's rewrite in such a turn, and a deleted one's was copied from a shared calendar, so
        # every title is third-party text: the least-trusted origin wins (AD-38 N2).
        return action_parts(action.capability, payload.arguments, title_origin=Origin.THIRD_PARTY)

    def _asked_in(self, ctx: TrustedContext, action: StoredAction) -> OwnerInterface:
        """The interface of the turn that proposed the write: one read joining the turn to its
        source event. A turn that is gone was a Telegram one, where the notice went."""
        seq = None if action.turn_id is None else _parse_turn(action.turn_id)
        if seq is None:
            return OwnerInterface.TELEGRAM
        try:
            with self._store.db.reader() as conn:
                row = conn.execute(
                    "SELECT e.resource_id AS resource FROM conversation_turns t"
                    " JOIN source_events e ON e.owner_id = t.owner_id AND e.event_id = t.event_id"
                    " WHERE t.owner_id = ? AND t.seq = ? AND t.role = 'owner'",
                    (ctx.owner_id, seq),
                ).fetchone()
        except sqlite3.Error:
            return OwnerInterface.TELEGRAM
        return OwnerInterface.TELEGRAM if row is None else interface_of(row["resource"])

    # --- deciding --------------------------------------------------------------------------

    def answer(
        self,
        ctx: TrustedContext,
        item_id: str,
        *,
        digest: str,
        approve: bool,
        interface: OwnerInterface,
        proof: InterfaceCodeProof | None,
        now: datetime,
        language: str | None = None,
    ) -> Answered | Refusal:
        """Decide one item. `digest` is the client's: the change the owner saw. A Yes to a `code`
        kind needs a `ProofVia.CODE` proof (a spent app code) for this item, this digest and this
        interface, and a tap proof gives `NEEDS_CODE`; a Yes to a calendar write takes either; a
        No needs none. Raises `sqlite3.Error` only when nothing was removed or written (a busy
        store), so the caller may keep the code and try again; every failure after an item was
        removed is a `Refusal` that says nothing was applied."""
        if ctx.channel is not TrustedChannel.CLI or interface not in (
            OwnerInterface.APP,
            OwnerInterface.TERMINAL,
        ):
            # A programming error, never a response: only the app and the terminal decide here.
            raise PaError(ErrorCategory.PERMISSION_DENIED, "only the app or the terminal decide")
        # The item being decided is left to its own apply, which reads its target again and says
        # `stale` (and removes it); a sweep first would only turn that into "unknown".
        self.sweep(ctx, now, keep=item_id)
        found = self.lookup(ctx, item_id, now)
        match found.state:
            case LookupState.UNKNOWN:
                return Refusal.UNKNOWN
            case LookupState.DECIDED:
                return Refusal.ALREADY_DECIDED
            case LookupState.EXPIRED:
                return Refusal.EXPIRED
            case LookupState.LIVE:
                pass
        kind = found.kind
        if kind is None:  # a live item always has a kind; none means it is not one
            return Refusal.UNKNOWN
        if not _same(found.digest, digest):
            return Refusal.STALE
        if (
            approve
            and found.confirm_with is ConfirmWith.CODE
            and (
                proof is None
                or proof.via is not ProofVia.CODE
                or not self._proof_matches(proof, item_id, digest, interface)
            )
        ):
            return Refusal.NEEDS_CODE
        if kind is ConfirmationKind.CALENDAR:
            result = self._decide_calendar(ctx, item_id, digest, approve, interface, proof, now)
        else:
            result = self._decide_book(ctx, kind, item_id, digest, approve, interface, language)
        try:
            if self.lookup(ctx, item_id, now).state is not LookupState.LIVE:
                # The item left (a decision, or a change that no longer fits): every session's app
                # code for it goes too.
                self._announce((item_id,))
        except sqlite3.Error:
            # The decision is made; a store error here must not turn it into a failure. The
            # listeners catch up with the next sweep.
            pass
        return result

    @staticmethod
    def _proof_matches(
        proof: InterfaceCodeProof, item_id: str, digest: str, interface: OwnerInterface
    ) -> bool:
        return (
            hmac.compare_digest(proof.subject.encode(), item_id.encode())
            and hmac.compare_digest(proof.digest.encode(), digest.encode())
            and proof.interface is interface
        )

    def _decide_calendar(
        self,
        ctx: TrustedContext,
        item_id: str,
        digest: str,
        approve: bool,
        interface: OwnerInterface,
        proof: InterfaceCodeProof | None,
        now: datetime,
    ) -> Answered | Refusal:
        if approve and (
            proof is None or not self._proof_matches(proof, item_id, digest, interface)
        ):
            return Refusal.NEEDS_CODE
        result = self._approvals.answer_confirmation_here(
            ctx,
            action_id=item_id,
            payload_hash=digest,
            approve=approve,
            interface=interface,
            proof=proof if approve else None,
            now=now,
        )
        if isinstance(result, ApprovalReceipt):
            self._log(ConfirmationKind.CALENDAR, interface, "done" if approve else "declined")
            if approve:
                return Answered(Outcome.APPROVED, APPROVED_LINE)
            return Answered(Outcome.DECLINED, str(not_done(DECLINED_REASON)))
        refusal = _CALENDAR_REFUSALS[result]
        self._log(
            ConfirmationKind.CALENDAR,
            interface,
            "stale" if refusal is Refusal.STALE else "failed",
        )
        return refusal

    def _decide_book(
        self,
        ctx: TrustedContext,
        kind: ConfirmationKind,
        item_id: str,
        digest: str,
        approve: bool,
        interface: OwnerInterface,
        language: str | None,
    ) -> Answered | Refusal:
        owner = str(ctx.owner_id)
        book = self._book(kind)
        taken = [False]  # set once this call removed the item from its book
        try:
            line = self._take_and_apply(
                ctx, kind, item_id, digest, approve, interface, language, taken
            )
        except PaError as exc:
            return self._after_failure(
                book, kind, owner, item_id, interface, exc.category, taken[0]
            )
        except sqlite3.Error:
            if book.decided(owner, item_id) is None:
                raise  # nothing was removed: the caller may try again with the same code
            return self._not_applied(kind, interface)
        except Exception:  # a fault after a removal must never read as a Yes
            return self._not_applied(kind, interface)
        self._log(kind, interface, "done" if approve else "declined")
        return Answered(Outcome.DONE if approve else Outcome.DECLINED, line)

    def _take_and_apply(
        self,
        ctx: TrustedContext,
        kind: ConfirmationKind,
        item_id: str,
        digest: str,
        approve: bool,
        interface: OwnerInterface,
        language: str | None,
        taken: list[bool],
    ) -> str:
        decider = interface.value
        answer = "yes" if approve else "no"
        owner = str(ctx.owner_id)
        declined = str(not_done(DECLINED_REASON, language))
        match kind:
            case ConfirmationKind.EDIT:
                held = self._edits.take(owner, item_id, digest, decider=decider, answer=answer)
                taken[0] = True
                if not approve:
                    return declined
                edit = held.payload
                if not _same(held.digest, edit.digest()):
                    raise PaError(ErrorCategory.PERMISSION_DENIED, "the held change was altered")
                return "\n".join(apply_edit(ctx, self._store, self._clock, edit, language))
            case ConfirmationKind.SITE:
                chat = APP_CHAT_ID if interface is OwnerInterface.APP else CLI_CHAT_ID
                done = self._sites.take_item(
                    SitesCaller(ctx, chat), item_id, digest, decider=decider, approve=approve
                )
                return declined if done is None else done.text
            case ConfirmationKind.SOURCE_DISCONNECT:
                reply = self._tools.take(
                    ctx, item_id, digest, decider=decider, approve=approve, language=language
                )
                if approve and reply.shape is ReplyShape.REFUSED:
                    raise PaError(ErrorCategory.STALE_REVISION, "the request could not be applied")
                return str(reply.text) if approve else declined
            case ConfirmationKind.SKILL_UNDO:
                undone = self._undos.take(owner, item_id, digest, decider=decider, answer=answer)
                taken[0] = True
                if not approve:
                    return declined
                learned = undone.payload
                if not _same(undone.digest, learned.digest()):
                    raise PaError(ErrorCategory.PERMISSION_DENIED, "the held undo changed")
                if isinstance(learned, ActionWorkflowUndo):
                    return undo_action_workflow(ctx, self._store, self._clock, learned, language)
                registry = SkillRegistry(self._store, self._clock)
                current = registry.get_chat_skill(ctx, learned.name)
                if current is None:
                    raise PaError(ErrorCategory.INVALID_INPUT, "no chat skill has that name")
                if current.content_hash != learned.content_hash:
                    raise PaError(ErrorCategory.STALE_REVISION, "the skill changed")
                registry.remove_chat_skill(ctx, learned.name, turn_id=_SKILL_UNDO_TURN)
                return str(object_line("skill_removed", learned.name, language))
            case ConfirmationKind.WORKFLOW_ON:
                taken_offer = self._workflows.take(
                    owner, item_id, digest, decider=decider, answer=answer
                )
                taken[0] = True
                offer = taken_offer.payload
                if not approve:
                    return declined
                if not _same(taken_offer.digest, offer.digest()):
                    raise PaError(ErrorCategory.PERMISSION_DENIED, "the held offer changed")
                if isinstance(offer, ActionWorkflowOffer):
                    return self._switch_on_action(ctx, offer, language)
                switched = SkillListing(self._store, self._clock).switch_on_offered(
                    ctx, offer.name, offer.version, offer.content_hash
                )
                if switched.refused:
                    raise PaError(ErrorCategory.STALE_REVISION, "the workflow is not as shown")
                return str(object_line("workflow_on", f"{offer.name} v{offer.version}", language))
            case ConfirmationKind.COMMAND:
                held_command = self._commands.take(
                    owner, item_id, digest, decider=decider, answer=answer
                )
                taken[0] = True
                if not approve:
                    return declined
                command = held_command.payload
                if not _same(held_command.digest, command.digest()):
                    raise PaError(ErrorCategory.PERMISSION_DENIED, "the held command changed")
                if self._command_target_gone(ctx, command):
                    raise PaError(ErrorCategory.STALE_REVISION, "the target is gone")
                if self._apply_command is None:
                    raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "no command channel")
                applied = self._apply_command(ctx, command, interface, language)
                if applied.category is not None:
                    raise PaError(ErrorCategory(applied.category), "the command was refused")
                return applied.text
            case ConfirmationKind.CALENDAR:
                raise PaError(ErrorCategory.INVALID_INPUT, "a calendar item is not a book item")

    def _switch_on_action(
        self, ctx: TrustedContext, offer: ActionWorkflowOffer, language: str | None
    ) -> str:
        """The one place an action workflow is switched on by the owner's spent code. `decide`
        has already refused any proof that is not a spent code. The stored version must still
        be exactly the one offered and still checked; the hash the owner approved is the
        compare-and-set of the activation."""
        workflows = self._awf_store()
        stored = workflows.get(ctx, offer.workflow_id, offer.version)
        if stored is None or stored.payload_hash != offer.content_hash:
            raise PaError(ErrorCategory.STALE_REVISION, "the workflow is not as shown")
        if (
            stored.state not in _SWITCHABLE
        ):  # the store's table: off and stale come on with the code
            raise PaError(ErrorCategory.STALE_REVISION, "the workflow cannot be switched on")
        done = StoreLifecycle(workflows, AwfIndex(self._store, workflows, self._clock)).activate(
            ctx, stored, ActivationVia.OWNER_CODE, expected_hash=offer.content_hash
        )
        return str(object_line("awf_on", f"{done.workflow.name} v{done.version}", language))

    def _after_failure(
        self,
        book: _Book,
        kind: ConfirmationKind,
        owner: str,
        item_id: str,
        interface: OwnerInterface,
        category: ErrorCategory,
        taken: bool,
    ) -> Refusal:
        """A typed failure. Before the removal it is the book's own refusal; after it, the change
        was not applied and the item is gone. `taken` says this call removed the item (known for
        the books the desk takes from itself; the site and disconnect services take and apply in
        one call, so for them a tombstone stands in)."""
        removed = taken or book.decided(owner, item_id) is not None
        if category is ErrorCategory.PERMISSION_DENIED:
            if taken:
                return self._not_applied(kind, interface)  # a check after the removal failed
            return Refusal.ALREADY_DECIDED if removed else Refusal.UNKNOWN
        if category is ErrorCategory.APPROVAL_EXPIRED and not removed:
            return Refusal.EXPIRED
        if category is ErrorCategory.STALE_REVISION:
            if removed:
                self._log(kind, interface, "stale")
            return Refusal.STALE
        if not removed:
            return Refusal.NOT_APPLIED
        return self._not_applied(kind, interface)

    def _not_applied(self, kind: ConfirmationKind, interface: OwnerInterface) -> Refusal:
        self._log(kind, interface, "failed")
        return Refusal.NOT_APPLIED

    @staticmethod
    def _log(kind: ConfirmationKind, interface: OwnerInterface, outcome: str) -> None:
        """One content-free line: the outcome as its code, the kind as its ref, the interface as
        its source. (The activity logger keeps only lines of that fixed shape.)"""
        log_activity("confirm", outcome, ref=f"kind_{kind.value}", source=interface.value)

    # --- sweeping --------------------------------------------------------------------------

    def sweep(
        self, ctx: TrustedContext, now: datetime, *, keep: str | None = None
    ) -> tuple[str, ...]:
        """Drop what can no longer be applied as shown, per kind. Reads the store, so it runs in
        a worker thread, never on the event loop. Returns the IDs that went. `keep` names one
        edit the verdicts leave alone (the one being decided): its own apply says `stale`. Every
        other kind always gets its verdict, so a proposal whose turn or connection is gone is
        unknown when answered."""
        del now  # expiry is the books' own; the verdicts below read the store
        owner = str(ctx.owner_id)

        def mine(item: HeldItem[Any]) -> bool:
            return keep is None or not _same(item.item_id, keep)

        def always(item: HeldItem[Any]) -> bool:
            del item
            return True

        dropped: list[str] = []
        dropped += self._purge(
            self._book(ConfirmationKind.EDIT),
            owner,
            lambda item: mine(item) and edit_is_stale(ctx, self._store, self._clock, item.payload),
        )
        for kind in (
            ConfirmationKind.SITE,
            ConfirmationKind.SKILL_UNDO,
            ConfirmationKind.WORKFLOW_ON,
        ):
            dropped += self._purge(
                self._book(kind),
                owner,
                lambda item: (
                    always(item) and (self._turn_gone(ctx, item) or self._awf_gone(ctx, item))
                ),
            )
        dropped += self._purge(
            self._book(ConfirmationKind.COMMAND),
            owner,
            lambda item: mine(item) and self._command_target_gone(ctx, item.payload),
        )
        dropped += self._purge(
            self._book(ConfirmationKind.SOURCE_DISCONNECT),
            owner,
            lambda item: always(item) and self._connection_gone(ctx, item.payload),
        )
        gone = tuple(dropped)
        self._announce(gone)
        return gone

    @staticmethod
    def _purge(book: _Book, owner: str, drop: Callable[[HeldItem[Any]], bool]) -> list[str]:
        candidates: list[str] = []

        def verdict(item: HeldItem[Any]) -> bool:
            dropped = drop(item)
            if dropped:
                candidates.append(item.item_id)
            return dropped

        book.purge(owner, verdict)
        if not candidates:
            return []
        live = {item.item_id for item in book.held(owner, None)}
        return [item_id for item_id in candidates if item_id not in live]

    def _turn_gone(self, ctx: TrustedContext, item: HeldItem[Any]) -> bool:
        """The chat turn an item came from no longer exists (its message was erased). An item with
        no turn (a command, a background step) is kept until it expires."""
        seq = _parse_turn(item.turn_id) if item.turn_id else None
        if seq is None:
            return False
        try:
            return ConversationLog(self._store, self._clock).turn_view(ctx, seq) is None
        except sqlite3.Error:
            return False

    def _command_target_gone(self, ctx: TrustedContext, command: HeldCommand) -> bool:
        """A forget whose note is gone, or an enable whose skill is gone, can no longer run as
        shown. The other kinds name no stored target. A read that fails keeps the item."""
        try:
            match command.kind:
                case HeldCommandKind.FORGET_NOTE | HeldCommandKind.FORGET_NOTE_MESSAGES:
                    ids = [n.note_id for n in OwnerNotes(self._store, self._clock).list(ctx)]
                    resolve_note_ref(ids, command.argument)
                    return False
                case HeldCommandKind.SKILL_ENABLE:
                    name = command.argument.split()[0] if command.argument.split() else ""
                    scope = SkillRegistry(self._store, self._clock).scope_of(ctx, name)
                    return scope is None
                case _:
                    return False
        except PaError:
            return True
        except sqlite3.Error:
            return False

    def _awf_gone(self, ctx: TrustedContext, item: HeldItem[Any]) -> bool:
        """An action workflow's item whose workflow was erased with its source message, or is no
        longer the version and text it was offered for."""
        held = item.payload
        if not isinstance(held, ActionWorkflowUndo | ActionWorkflowOffer):
            return False
        try:
            stored = self._awf_store().get(ctx, held.workflow_id, held.version)
        except sqlite3.Error:
            return False
        return stored is None or stored.payload_hash != held.content_hash

    def _connection_gone(self, ctx: TrustedContext, request: DisconnectRequest) -> bool:
        try:
            found = self._store.connections.get_connection(ctx, ConnectionId(request.connection_id))
        except sqlite3.Error:
            return False
        return found is None or found.state is ConnectionState.FORGOTTEN

    # --- the erasure seam ------------------------------------------------------------------

    def count(self, scope: ErasureScope) -> int:
        """How many held items a forget of `scope` would take away (the H5a `held` seam): held
        edits and items that derive from chat. Reads the books only, so it is cheap and safe from
        any thread. A scope that reaches no chat-derived item counts none."""
        owner = self._owner
        edits = self._edits.held(owner, None)
        match scope.kind:
            case ScopeKind.CHAT:
                chat_items = sum(
                    1
                    for kind in (
                        ConfirmationKind.SITE,
                        ConfirmationKind.SKILL_UNDO,
                        ConfirmationKind.WORKFLOW_ON,
                    )
                    for item in self._book(kind).held(owner, None)
                    if item.turn_id
                )
                return len(edits) + chat_items  # a held command holds no chat text: none
            case ScopeKind.NOTE | ScopeKind.NOTE_SOURCES:
                held_edits = sum(
                    1
                    for item in edits
                    if scope.note_id is not None
                    and item.payload.kind not in TASK_KINDS
                    and item.payload.kind is not EditKind.TASK_CREATE
                    and item.payload.target == scope.note_id
                )
                held_forgets = sum(
                    1
                    for item in self._commands.held(owner, None)
                    if scope.note_id is not None
                    and item.payload.kind
                    in (HeldCommandKind.FORGET_NOTE, HeldCommandKind.FORGET_NOTE_MESSAGES)
                    and _names_note(item.payload.argument, scope.note_id)
                )
                return held_edits + held_forgets
            case ScopeKind.CONNECTION:
                return sum(
                    1
                    for item in self._book(ConfirmationKind.SOURCE_DISCONNECT).held(owner, None)
                    if scope.connection_id is not None
                    and item.payload.connection_id == str(scope.connection_id)
                )
            case ScopeKind.CHAT_OF_SOURCE:
                return 0

    def _book(self, kind: ConfirmationKind) -> _Book:
        return next(b for b in self._books if b.kind is kind)


def _names_note(ref: str, note_id: str) -> bool:
    """Does the held command's note reference name this note? Resolved among this one ID, so a
    reference to any other note does not match."""
    try:
        return resolve_note_ref([note_id], ref) == note_id
    except PaError:
        return False


_CALENDAR_REFUSALS: Mapping[InterfaceRefusal, Refusal] = MappingProxyType(
    {
        InterfaceRefusal.UNKNOWN: Refusal.UNKNOWN,
        InterfaceRefusal.WRONG_MODE: Refusal.UNKNOWN,
        InterfaceRefusal.ALREADY_DECIDED: Refusal.ALREADY_DECIDED,
        InterfaceRefusal.EXPIRED: Refusal.EXPIRED,
        InterfaceRefusal.HASH_MISMATCH: Refusal.STALE,
        InterfaceRefusal.STALE: Refusal.STALE,
        InterfaceRefusal.RECOVERY_HOLD: Refusal.RECOVERY_HOLD,
        InterfaceRefusal.RESERVED: Refusal.ALREADY_DECIDED,
    }
)

__all__ = [
    "APPROVED_LINE",
    "CONFIRM_WITH",
    "Answered",
    "CommandApplied",
    "CommandApplier",
    "ConfirmWith",
    "ConfirmationDesk",
    "ConfirmationKind",
    "HeldRow",
    "Lookup",
    "LookupState",
    "Outcome",
    "Refusal",
]

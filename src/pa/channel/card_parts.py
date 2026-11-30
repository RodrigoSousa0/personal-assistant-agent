"""Typed preview parts for approval and confirmation cards (AD-38 S6, N2; H1b-B).

Pure functions from a stored typed payload to a list of parts. A part is either `fixed` (text code
wrote: a label from the tables below, a time or number formatted from a typed value) or `quoted`
(a value that came from somewhere else, shown whole with the least trusted origin it went
through). No renderer takes a model's reply or a stored preview line, so the model's prose cannot
stand in for what the owner is asked to approve (S6). Quoted text is cleaned for display only; a
part whose cleaning dropped characters says so with `altered`. It is never cut.

The name avoids a clash with `pa.ops.forget_preview.preview_parts`. There is no renderer for the
`command` kind here: it belongs to H1c.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from types import MappingProxyType
from typing import Any

from pydantic import ValidationError

from pa.actions.calendar_events import format_event_time
from pa.actions.policy import CAPABILITIES
from pa.channel.confirmations import clean_preview
from pa.channel.edit_confirm import EditKind, HeldEdit
from pa.core.clock import ensure_utc
from pa.core.models import CapabilityId, TimeWindow
from pa.core.results import ErrorCategory, PaError


class Origin(StrEnum):
    """Where a quoted value came from, least trusted first."""

    THIRD_PARTY = "third_party"
    MODEL = "model"
    OWNER = "owner"


_TRUST_ORDER = (Origin.THIRD_PARTY, Origin.MODEL, Origin.OWNER)


def least_trusted(*origins: Origin) -> Origin:
    """The origin a value that went through all of these carries (N2)."""
    if not origins:
        raise ValueError("a value needs at least one origin")
    return min(origins, key=_TRUST_ORDER.index)


class ValueSource(StrEnum):
    """Which way a quoted value reached the stored change."""

    INVITE_TITLE = "invite_title"
    SOURCE_TASK_TITLE = "source_task_title"
    PAGE_TEXT = "page_text"
    CHAT_TOOL_TITLE = "chat_tool_title"
    NOTE_TEXT = "note_text"
    CHAT_SITE_HOST = "chat_site_host"
    LEARNED_SKILL = "learned_skill"
    LEARNED_WORKFLOW = "learned_workflow"
    COMMAND_ARGUMENT = "command_argument"
    UNKNOWN = "unknown"


ORIGIN_OF_SOURCE: Mapping[ValueSource, Origin] = MappingProxyType(
    {
        ValueSource.INVITE_TITLE: Origin.THIRD_PARTY,
        ValueSource.SOURCE_TASK_TITLE: Origin.THIRD_PARTY,
        ValueSource.PAGE_TEXT: Origin.THIRD_PARTY,
        ValueSource.CHAT_TOOL_TITLE: Origin.MODEL,
        ValueSource.NOTE_TEXT: Origin.MODEL,
        ValueSource.CHAT_SITE_HOST: Origin.MODEL,
        ValueSource.LEARNED_SKILL: Origin.MODEL,
        ValueSource.LEARNED_WORKFLOW: Origin.MODEL,
        # Only an argument typed by the owner that reached the field without a model.
        ValueSource.COMMAND_ARGUMENT: Origin.OWNER,
        # Unknown provenance takes the least trusted origin.
        ValueSource.UNKNOWN: Origin.THIRD_PARTY,
    }
)


def origin_of(source: ValueSource) -> Origin:
    return ORIGIN_OF_SOURCE[source]


@dataclass(frozen=True, slots=True)
class Part:
    t: str
    origin: str | None
    text: str
    altered: bool

    def __post_init__(self) -> None:
        if self.t == "fixed":
            if self.origin is not None or self.altered:
                raise ValueError("a fixed part has no origin and is never altered")
        elif self.t == "quoted":
            if self.origin not in {o.value for o in Origin}:
                raise ValueError("a quoted part needs a known origin")
        else:
            raise ValueError("a part is fixed or quoted")

    def to_dict(self) -> dict[str, Any]:
        return {"t": self.t, "origin": self.origin, "text": self.text, "altered": self.altered}


@dataclass(frozen=True, slots=True)
class Quoted:
    """A value with its origin, as input to a renderer."""

    value: str
    origin: Origin


def fixed_part(text: str) -> Part:
    return Part(t="fixed", origin=None, text=text, altered=False)


def quoted_part(value: str, origin: Origin) -> Part:
    """The whole value, cleaned for display. `altered` when cleaning changed it."""
    shown = clean_preview(value)
    return Part(t="quoted", origin=origin.value, text=shown, altered=shown != value)


# --- label tables -----------------------------------------------------------------------------

_ACTION_LABELS: Mapping[CapabilityId, Mapping[str, str]] = MappingProxyType(
    {
        CapabilityId.CALENDAR_MOVE_EVENT: {"en": "Move event", "pt": "Mover evento"},
        CapabilityId.CALENDAR_CREATE_EVENT: {"en": "Create event", "pt": "Criar evento"},
        CapabilityId.CALENDAR_DELETE_EVENT: {"en": "Delete event", "pt": "Apagar evento"},
    }
)

_LABELS: Mapping[str, Mapping[str, str]] = MappingProxyType(
    {
        "en": {
            "move": "Move ",
            "create": "Create ",
            "delete": "Delete ",
            "to": " to ",
            "from_to": " · ",
            "until": " until ",
            "at": " · ",
            "task_create": "Add task: ",
            "task_done": "Mark done: ",
            "task_snooze": "Snooze: ",
            "task_accept": "Accept: ",
            "task_dismiss": "Dismiss: ",
            "task_reschedule": "Reschedule: ",
            "task_wait": "Wait on: ",
            "task_resume": "Resume: ",
            "task_step_done": "Step done: ",
            "note_update": "Change note ",
            "note_update_to": " to ",
            "note_forget": "Forget note: ",
            "note_pin": "Pin note: ",
            "note_unpin": "Unpin note: ",
            "site_allow": "Let John AI read ",
            "site_scheme": " over ",
            "site_start": ", starting at ",
            "site_prefixes": ", only under ",
            "site_refresh": ", refreshed every {n} h",
            "disconnect": "Disconnect account: ",
            "workflow_on": "Switch on procedure ",
            "workflow_version": " (version {n}), goal: ",
            "workflow_steps": ", steps: ",
            "skill_undo": "Undo skill: ",
            "sep": ", ",
            "win_from": "from ",
            "win_by": "by ",
            "win_to": " to ",
            "win_approx": "approx. ",
        },
        "pt": {
            "move": "Mover ",
            "create": "Criar ",
            "delete": "Apagar ",
            "to": " para ",
            "from_to": " · ",
            "until": " até ",
            "at": " · ",
            "task_create": "Adicionar tarefa: ",
            "task_done": "Marcar como feita: ",
            "task_snooze": "Adiar: ",
            "task_accept": "Aceitar: ",
            "task_dismiss": "Dispensar: ",
            "task_reschedule": "Reagendar: ",
            "task_wait": "Esperar por: ",
            "task_resume": "Retomar: ",
            "task_step_done": "Passo feito: ",
            "note_update": "Alterar nota ",
            "note_update_to": " para ",
            "note_forget": "Esquecer nota: ",
            "note_pin": "Fixar nota: ",
            "note_unpin": "Desafixar nota: ",
            "site_allow": "Deixar o John AI ler ",
            "site_scheme": " por ",
            "site_start": ", a começar em ",
            "site_prefixes": ", só em ",
            "site_refresh": ", atualizado a cada {n} h",
            "disconnect": "Desligar conta: ",
            "workflow_on": "Ligar o procedimento ",
            "workflow_version": " (versão {n}), objetivo: ",
            "workflow_steps": ", passos: ",
            "skill_undo": "Desfazer competência: ",
            "sep": ", ",
            "win_from": "de ",
            "win_by": "até ",
            "win_to": " a ",
            "win_approx": "aprox. ",
        },
    }
)


def _label(key: str, language: str) -> str:
    table = _LABELS.get(language, _LABELS["en"])
    return table[key]


def action_label(capability: CapabilityId, language: str = "en") -> str:
    """The closed label of an approval card's action."""
    labels = _ACTION_LABELS.get(capability)
    if labels is None:
        raise PaError(ErrorCategory.INVALID_INPUT, "the capability has no approval card")
    return labels.get(language, labels["en"])


# --- calendar actions -------------------------------------------------------------------------

SHOWN_FIELDS: Mapping[CapabilityId, frozenset[str]] = MappingProxyType(
    {
        CapabilityId.CALENDAR_MOVE_EVENT: frozenset({"title", "start", "end"}),
        CapabilityId.CALENDAR_CREATE_EVENT: frozenset({"title", "start", "end"}),
        CapabilityId.CALENDAR_DELETE_EVENT: frozenset({"title", "start"}),
    }
)

FIXED_BY_CODE: Mapping[CapabilityId, Mapping[str, str]] = MappingProxyType(
    {
        CapabilityId.CALENDAR_MOVE_EVENT: MappingProxyType(
            {
                "calendar_id": "the calendar is the connected one, chosen by code",
                "event_id": "the provider's event ID, read from the store by code",
                "etag": "the precondition the event was read at, set by code",
            }
        ),
        CapabilityId.CALENDAR_CREATE_EVENT: MappingProxyType(
            {
                "calendar_id": "the calendar is the connected one, chosen by code",
                "event_key": "derived by code from the effect's identity",
            }
        ),
        CapabilityId.CALENDAR_DELETE_EVENT: MappingProxyType(
            {
                "calendar_id": "the calendar is the connected one, chosen by code",
                "event_key": "the provider's event ID, read from the calendar by code",
                "etag": "the precondition the event was read at, set by code",
            }
        ),
    }
)


def _time(value: object, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise PaError(ErrorCategory.INVALID_INPUT, f"argument '{name}' must be a timestamp")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise PaError(ErrorCategory.INVALID_INPUT, f"argument '{name}' is not a timestamp") from exc
    if parsed.tzinfo is None:
        raise PaError(ErrorCategory.INVALID_INPUT, f"argument '{name}' must be aware")
    return format_event_time(ensure_utc(parsed))


def action_parts(
    capability: CapabilityId,
    arguments: Mapping[str, Any],
    *,
    title_origin: Origin,
    language: str = "en",
) -> list[Part]:
    """The parts of a calendar write's card. `title_origin` is the least trusted origin of the
    title (an invite's title is `third_party`, a chat tool's `model`). Raises for a capability
    with no card (`notify_owner` is automatic) and for arguments that are not exactly the
    capability's own."""
    shown = SHOWN_FIELDS.get(capability)
    fixed = FIXED_BY_CODE.get(capability)
    if shown is None or fixed is None:
        raise PaError(ErrorCategory.INVALID_INPUT, "the capability has no approval card")
    spec = CAPABILITIES[capability]
    given = set(arguments)
    if not spec.arguments <= given or not given <= spec.arguments | spec.optional_arguments:
        raise PaError(ErrorCategory.INVALID_INPUT, "the arguments are not the capability's own")
    title = arguments["title"]
    if not isinstance(title, str) or not title:
        raise PaError(ErrorCategory.INVALID_INPUT, "argument 'title' must be non-empty text")
    name = quoted_part(title, title_origin)
    start = _time(arguments["start"], "start")
    if capability is CapabilityId.CALENDAR_MOVE_EVENT:
        end = _time(arguments["end"], "end")
        return [
            fixed_part(_label("move", language)),
            name,
            fixed_part(f"{_label('to', language)}{start}{_label('until', language)}{end}"),
        ]
    if capability is CapabilityId.CALENDAR_CREATE_EVENT:
        end = _time(arguments["end"], "end")
        return [
            fixed_part(_label("create", language)),
            name,
            fixed_part(f"{_label('at', language)}{start}{_label('until', language)}{end}"),
        ]
    return [
        fixed_part(_label("delete", language)),
        name,
        fixed_part(f"{_label('at', language)}{start}"),
    ]


# --- held edits -------------------------------------------------------------------------------

_NEEDS_SUBJECT = frozenset(
    {
        EditKind.TASK_DONE,
        EditKind.TASK_SNOOZE,
        EditKind.TASK_ACCEPT,
        EditKind.TASK_DISMISS,
        EditKind.TASK_RESCHEDULE,
        EditKind.TASK_WAIT,
        EditKind.TASK_RESUME,
        EditKind.TASK_STEP_DONE,
        EditKind.NOTE_UPDATE,
        EditKind.NOTE_FORGET,
        EditKind.NOTE_PIN,
        EditKind.NOTE_UNPIN,
    }
)
_WITH_WHEN = frozenset(
    {EditKind.TASK_SNOOZE, EditKind.TASK_RESCHEDULE, EditKind.TASK_WAIT, EditKind.TASK_CREATE}
)
# A new task and a wait may leave the time out; a snooze and a reschedule may not.
_WHEN_REQUIRED = frozenset({EditKind.TASK_SNOOZE, EditKind.TASK_RESCHEDULE})
_PLAIN_VERBS: Mapping[EditKind, str] = MappingProxyType(
    {
        EditKind.TASK_DONE: "task_done",
        EditKind.TASK_ACCEPT: "task_accept",
        EditKind.TASK_DISMISS: "task_dismiss",
        EditKind.TASK_RESUME: "task_resume",
        EditKind.TASK_STEP_DONE: "task_step_done",
        EditKind.NOTE_FORGET: "note_forget",
        EditKind.NOTE_PIN: "note_pin",
        EditKind.NOTE_UNPIN: "note_unpin",
        EditKind.TASK_SNOOZE: "task_snooze",
        EditKind.TASK_RESCHEDULE: "task_reschedule",
        EditKind.TASK_WAIT: "task_wait",
    }
)
EDIT_KINDS_RENDERED = frozenset(_PLAIN_VERBS) | {EditKind.TASK_CREATE, EditKind.NOTE_UPDATE}


def _when_parts(when: str, language: str) -> list[Part]:
    """A snooze or due time. A bare timestamp is formatted by code; a `TimeWindow` JSON is read
    into typed values. A window's label is another person's words, so it is quoted."""
    try:
        return [fixed_part(_time(when, "when"))]
    except PaError:
        pass
    try:
        window = TimeWindow.model_validate(json.loads(when))
    except (ValueError, ValidationError) as exc:
        raise PaError(ErrorCategory.INVALID_INPUT, "the time is not a timestamp or window") from exc
    parts: list[Part] = []
    first: str | None = None
    last: str | None = None
    if window.start or window.end:
        first = format_event_time(window.start) if window.start else None
        last = format_event_time(window.end) if window.end else None
    else:
        start_day: date | None = window.start_day
        end_day: date | None = window.end_day
        first = start_day.isoformat() if start_day else None
        last = end_day.isoformat() if end_day else None
    text = ""
    if first and last:
        text = f"{_label('win_from', language)}{first}{_label('win_to', language)}{last}"
    elif first:
        text = f"{_label('win_from', language)}{first}"
    elif last:
        text = f"{_label('win_by', language)}{last}"
    if window.uncertain:
        text = f"{_label('win_approx', language)}{text}"
    if text:
        parts.append(fixed_part(text))
    if window.label:
        if parts:
            parts.append(fixed_part(" "))
        parts.append(quoted_part(window.label, Origin.THIRD_PARTY))
    if not parts:
        raise PaError(ErrorCategory.INVALID_INPUT, "the window shows nothing")
    return parts


def edit_parts(
    edit: HeldEdit,
    *,
    subject: Quoted | None = None,
    text_origin: Origin,
    language: str = "en",
) -> list[Part]:
    """The parts of a held edit's card. `subject` is the target's title or text read by code from
    the store, with its origin (a `source` task's title is `third_party`). `edit.text` is the new
    task title or note text, `text_origin` its origin. `edit.preview`, which a caller may have
    written from model words, is never read."""
    try:
        kind = EditKind(edit.kind)
    except ValueError as exc:
        raise PaError(ErrorCategory.INVALID_INPUT, "the change has no preview") from exc
    if kind not in EDIT_KINDS_RENDERED:
        raise PaError(ErrorCategory.INVALID_INPUT, "the change has no preview")
    if kind in _NEEDS_SUBJECT and subject is None:
        raise PaError(ErrorCategory.INVALID_INPUT, "the change's target was not read")
    missing = PaError(ErrorCategory.INVALID_INPUT, "the change's target was not read")
    parts: list[Part]
    if kind is EditKind.TASK_CREATE:
        if not edit.text:
            raise PaError(ErrorCategory.INVALID_INPUT, "a new task needs a title")
        parts = [fixed_part(_label("task_create", language)), quoted_part(edit.text, text_origin)]
    elif kind is EditKind.NOTE_UPDATE:
        if subject is None:
            raise missing
        if not edit.text:
            raise PaError(ErrorCategory.INVALID_INPUT, "a note change needs text")
        parts = [
            fixed_part(_label("note_update", language)),
            quoted_part(subject.value, subject.origin),
            fixed_part(_label("note_update_to", language)),
            quoted_part(edit.text, text_origin),
        ]
    else:
        if subject is None:
            raise missing
        parts = [
            fixed_part(_label(_PLAIN_VERBS[kind], language)),
            quoted_part(subject.value, subject.origin),
        ]
    if kind in _WITH_WHEN and (edit.when or kind in _WHEN_REQUIRED):
        parts.append(fixed_part(_label("from_to", language)))
        parts.extend(_when_parts(edit.when, language))
    return parts


# --- sites, disconnects, workflows, skills ------------------------------------------------------


def site_parts(
    *,
    host: str,
    host_source: ValueSource,
    scheme: str,
    start_path: str,
    prefixes: Sequence[str],
    refresh_hours: int,
    language: str = "en",
) -> list[Part]:
    """A site the owner is asked to allow. The host, start path and prefixes share the host's
    origin: they were typed or written together."""
    origin = origin_of(host_source)
    if scheme not in {"https", "http"}:
        raise PaError(ErrorCategory.INVALID_INPUT, "the scheme is not shown as typed")
    parts = [
        fixed_part(_label("site_allow", language)),
        quoted_part(host, origin),
        fixed_part(f"{_label('site_scheme', language)}{scheme}{_label('site_start', language)}"),
        quoted_part(start_path, origin),
        fixed_part(_label("site_prefixes", language)),
    ]
    for index, prefix in enumerate(prefixes):
        if index:
            parts.append(fixed_part(_label("sep", language)))
        parts.append(quoted_part(prefix, origin))
    parts.append(fixed_part(_label("site_refresh", language).format(n=int(refresh_hours))))
    return parts


class AccountLabel(StrEnum):
    """The closed set of accounts a disconnect card may name. A provider's display name or an
    email address is never one of them."""

    GMAIL = "gmail"
    GOOGLE_CALENDAR = "google_calendar"
    WHATSAPP = "whatsapp"


_ACCOUNT_NAMES: Mapping[AccountLabel, str] = MappingProxyType(
    {
        AccountLabel.GMAIL: "Gmail",
        AccountLabel.GOOGLE_CALENDAR: "Google Calendar",
        AccountLabel.WHATSAPP: "WhatsApp",
    }
)


def source_disconnect_parts(account: str, *, language: str = "en") -> list[Part]:
    """`account` must be one of `AccountLabel`; anything else (a display name, an email) raises,
    because the shown name is fixed text that code wrote."""
    try:
        label = AccountLabel(account)
    except ValueError as exc:
        raise PaError(ErrorCategory.INVALID_INPUT, "the account is not a known label") from exc
    return [fixed_part(f"{_label('disconnect', language)}{_ACCOUNT_NAMES[label]}")]


def workflow_on_parts(
    *,
    name: str,
    version: int,
    goal: str,
    steps: Sequence[str],
    language: str = "en",
) -> list[Part]:
    """A workflow the owner is asked to switch on. A workflow is learned, so its words are
    `model` text, and every stored step is shown whole."""
    origin = origin_of(ValueSource.LEARNED_WORKFLOW)
    parts = [
        fixed_part(_label("workflow_on", language)),
        quoted_part(name, origin),
        fixed_part(_label("workflow_version", language).format(n=int(version))),
        quoted_part(goal, origin),
        fixed_part(_label("workflow_steps", language)),
    ]
    for index, step in enumerate(steps):
        if index:
            parts.append(fixed_part(_label("sep", language)))
        parts.append(quoted_part(step, origin))
    return parts


def skill_undo_parts(name: str, *, language: str = "en") -> list[Part]:
    return [
        fixed_part(_label("skill_undo", language)),
        quoted_part(name, origin_of(ValueSource.LEARNED_SKILL)),
    ]


# What each held command says it does, written by code (AD-38 N3, H1c). Keyed by the value of
# `pa.channel.held_commands.HeldCommandKind`; this module does not import it, so a test pins the
# key set. A forget says what goes "as of now": the counts are read again when it runs.
_COMMAND_LABELS: Mapping[str, Mapping[str, str]] = MappingProxyType(
    {
        "forget_chat": {
            "en": "Erase the whole John AI conversation, as it is when you confirm",
            "pt": "Apagar toda a conversa com o John AI, tal como estiver ao confirmar",
        },
        "forget_note": {
            "en": "Forget this memory, as it is when you confirm: ",
            "pt": "Esquecer esta memória, tal como estiver ao confirmar: ",
        },
        "forget_note_messages": {
            "en": "Forget this memory and the messages it came from, as they are when you "
            "confirm: ",
            "pt": "Esquecer esta memória e as mensagens de onde veio, tal como estiverem ao "
            "confirmar: ",
        },
        "skill_enable": {"en": "Switch on skill: ", "pt": "Ligar a competência: "},
        "skills_learning_on": {
            "en": "Let John AI draft and test workflows by itself",
            "pt": "Deixar o John AI preparar e testar fluxos sozinho",
        },
        "sites_refresh": {
            "en": "Read trusted sites again soon: ",
            "pt": "Ler os sites de confiança outra vez em breve: ",
        },
        "include_sender": {
            "en": "Read this sender again: ",
            "pt": "Voltar a ler este remetente: ",
        },
    }
)
COMMAND_KINDS = frozenset(_COMMAND_LABELS)
_ALL_SITES = {"en": "all trusted sites", "pt": "todos os sites de confiança"}


def command_parts(kind: str, argument: str, *, language: str = "en") -> list[Part]:
    """The card of a held command: a fixed label per kind and the argument as the owner's own
    quoted words, whole (N2). A kind with no argument is the label alone."""
    labels = _COMMAND_LABELS.get(kind)
    if labels is None:
        raise PaError(ErrorCategory.INVALID_INPUT, "the command has no card")
    label = labels.get(language, labels["en"])
    if kind in {"forget_chat", "skills_learning_on"}:
        return [fixed_part(label)]
    if kind == "sites_refresh" and not argument:
        return [fixed_part(label + _ALL_SITES.get(language, _ALL_SITES["en"]))]
    return [fixed_part(label), quoted_part(argument, Origin.OWNER)]

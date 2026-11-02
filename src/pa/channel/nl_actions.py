"""Plain-language actions: the owner tells John what to do and John does it, or prepares it for
approval (D4.12).

`pa.agents.intent` labels one message of the paired owner. This module runs the label. It is the
only place a sentence becomes a change, and it adds no authority of its own:

- **Owner-local actions run at once**, through the services the commands use. A new task is
  `ObligationService.create_owner_authored`; accept, dismiss and done are
  `OwnerCommandHandler.decide`; a correction is `correct_text`; pause and resume are
  `set_connection_state`. Their refusal rules (compare-and-set on the revision, the erased-source
  refusal, the owner-channel check) are the commands' rules, because it is the same code. The
  reply says what was done and how to take it back.
- **A trusted web site is only proposed, and only from the owner's own words.** "Add
  example.org as a trusted site" becomes a `SitesService.add` proposal for the web address that
  code found in the owner's message (never one the model returned), and the reply holds the same
  one-use code the `/sites add` command shows. The sentence never confirms: the owner sends
  `/sites confirm <code>` himself, from the same chat, so the registration needs a line that no
  model and no third party can write.
- **Anything with an external effect is only proposed.** A calendar move becomes an
  `ActionProposal` through `ActionService.propose`, against the connection and event that code
  read from the owner's own calendar, and the reply is the exact approval request with its
  `/approve` line. Nothing is dispatched here. "Yes" and "do it" never approve; the router
  answers them with the fixed refusal. There is no capability to create an event, to message
  anyone or to pay, so those intents are answered with a fixed "I cannot do that yet".
- **Times are code's.** `resolve_time` resolves the owner's words against the message's own sent
  time in Europe/Brussels. A time that is not certain is a question, with one exception the
  owner can see: a bare hour from 07 to 12 for a reminder ("Friday at 10") is read as that hour,
  and the reply states the time it understood.
- **Targets are code's.** An ID typed in the message, an ordinal ("the second one") against the
  last `/tasks` listing, the words of a title, the task named in John's last reply, or the one
  candidate there is, in that order; otherwise John asks which one and lists the candidates.
  A target is an obligation of this owner in a state the action allows, or the action does not
  run.
- **Nothing is logged** but counts, and no text of the owner's reaches a log. The owner's words
  are echoed only in the owner's own chat, and not at all in minimal-reply mode.

A message delivered again changes nothing more: the task's creation key, the proposal's intent
key and the commands' compare-and-set all name the transport message or the revision.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from pa.actions.approvals import ApprovalService
from pa.actions.policy import POLICY_REVISION, spec_for
from pa.actions.proposals import ActionService, ProposedAction
from pa.agents.ask_text import action_hint, clean_text, detect_language, fold
from pa.agents.intent import Clarify, IntentLabel, ValidIntent, clarification
from pa.channel.commands import (
    TASK_LISTINGS,
    CommandResult,
    ListingMemory,
    OwnerCommandHandler,
    OwnerCommandServices,
    clean_line,
    due_text,
    local_time,
)
from pa.channel.owner_router import (
    MAX_CORRECTION_CHARS,
    ObligationDecision,
    ObligationDecisionKind,
    OwnerChannelConfig,
)
from pa.channel.prepared_notices import APPROVAL_TEMPLATE
from pa.channel.previews import render_approval_request
from pa.core.clock import OWNER_TIMEZONE, Clock, ensure_utc
from pa.core.ids import ConnectionId, EntityId, ObligationId, OwnerId
from pa.core.models import (
    ActionPayload,
    ActionState,
    AnchorProvenance,
    CapabilityId,
    Connection,
    ConnectionState,
    Obligation,
    ObligationState,
    OwnerCommand,
    OwnerCommandKind,
    TemporalAnchor,
    TemporalPrecision,
    TrustedChannel,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.store import Store
from pa.memory.agenda import AgendaEvent, AgendaReader
from pa.memory.calendar_projection import local_day_start
from pa.memory.conversation import Exchange, Turn
from pa.memory.feedback import FeedbackService
from pa.memory.temporal_resolve import (
    Reason,
    ResolvedPrecision,
    ResolvedTime,
    due_window,
    resolve_time,
)
from pa.obligations.service import COMPLETABLE_STATES, ObligationService
from pa.web.commands import SITES_PROPOSAL_TEMPLATE, SitesCaller, SitesService
from pa.web.urls import addresses_in

MAX_CANDIDATES_SHOWN = 5
MAX_TITLE_CHARS = 200
SEARCH_DAYS = 3  # today and the two days after it: where "my 3pm" is looked for
RECENT_REPLIES = 3  # earlier replies of John's read for "that task"
_BRUSSELS = ZoneInfo(OWNER_TIMEZONE)
_OBLIGATION_ID = re.compile(r"\bobl_[A-Za-z0-9_-]{1,100}\b")
_WORD = re.compile(r"[^\W_]{3,40}")
_WORD_ANY = re.compile(r"\w+")  # "it" is two letters
_TOKEN = re.compile(r"\w{3,80}")  # a connection ID keeps its underscores
_MORNING_HOURS = range(7, 13)  # a bare "10" for a reminder is read as 10:00

UNDO = (
    "If that was not what you meant, send /correct followed by what to fix.",
    "Se não era isso, envia /correct seguido do que devo corrigir.",
)


@dataclass(frozen=True, slots=True)
class NlReply:
    """What John says back, and what the reply is built from.

    `log_text` is what the conversation log keeps when it must differ from what is sent: an
    approval request carries a one-use nonce. It travels in the `notify_owner` payload that the
    outbox redacts once the notice is settled, and in the supervisor's undelivered memory until
    it is delivered; it is never in the conversation log, the plan, the cited set, the logs or
    the model's context. `cited` names the obligations the reply is about (`obligation:<id>`), so
    "mark that as done" can find the task John just spoke of, and so the reply goes when the
    obligation's source is erased."""

    text: str
    outcome: str
    cited: tuple[str, ...] = ()
    log_text: str | None = None
    # The notice template this text is sent under when code made it an approval request (set only
    # by `proposal_reply`): the channel then marks the approve command for tapping. None: an
    # ordinary answer.
    template: str | None = None


# The conversation log holds at most this many references per reply (`MAX_CITED`).
MAX_LISTED_CITES = 32

# --- fixed texts --------------------------------------------------------------------------------

_TEXT: dict[str, tuple[str, str]] = {
    "unsupported": (
        "I can't do that from chat yet. I can set reminders, accept, dismiss or finish tasks, "
        "record a correction, pause or resume a source, and use the skills you turned on "
        "(/skills lists them: adding or moving a calendar event, the agenda, your tasks).",
        "Ainda não consigo fazer isso por aqui. Sei criar lembretes, aceitar, descartar ou "
        "concluir tarefas, registar uma correção, pausar ou retomar uma fonte e usar as "
        "capacidades que ligaste (/skills lista-as: criar ou mover um evento, a agenda, as "
        "tuas tarefas).",
    ),
    "time_passed": (
        "That time has already passed. When should I remind you? Say the day and time.",
        "Essa hora já passou. Quando é que te devo lembrar? Diz o dia e a hora.",
    ),
    "no_candidates": (
        "I have no task that fits that. Send /tasks to see what is there.",
        "Não tenho nenhuma tarefa que corresponda. Envia /tasks para ver o que há.",
    ),
    "which": (
        "Which one do you mean? Say it with the ID, for example {example}:",
        "A qual te referes? Diz com o ID, por exemplo {example}:",
    ),
    "stale": (
        "That changed while I was working on it, so I changed nothing. Send /tasks and tell me "
        "again.",
        "Isso mudou enquanto eu tratava do assunto, por isso não alterei nada. Envia /tasks e "
        "diz-me outra vez.",
    ),
    "no_sites": (
        "Trusted web sites are not available here. Send /sites to see them.",
        "Os sites de confiança não estão disponíveis aqui. Envia /sites para os ver.",
    ),
    "site_proposal": (
        "I can read that site, but only after you confirm it. Nothing is added yet.\n{proposal}",
        "Posso ler esse site, mas só depois de confirmares. Ainda não adicionei nada.\n{proposal}",
    ),
    "refused": (
        "I could not do that: the task is not in a state that allows it, or what it came from "
        "was erased. Nothing changed.",
        "Não consegui: a tarefa não está num estado que o permita, ou aquilo de onde veio foi "
        "apagado. Nada mudou.",
    ),
    "failed": (
        "I could not do that right now. Nothing changed; please try again in a moment.",
        "Não consegui fazer isso agora. Nada mudou; tenta de novo daqui a pouco.",
    ),
    "control_source": (
        "That is the connection we are talking on, so I won't pause it from a sentence. If you "
        "mean it, send /pause {id} yourself.",
        "Essa é a ligação em que estamos a falar, por isso não a pauso por uma frase. Se é isso "
        "que queres, envia tu /pause {id}.",
    ),
    "no_source": (
        "I don't see a source like that to {verb}. Send /status to see the connections.",
        "Não vejo uma fonte assim para {verb}. Envia /status para ver as ligações.",
    ),
    "which_source": (
        "Which source do you mean? Send /{verb} followed by one of these IDs:",
        "A que fonte te referes? Envia /{verb} seguido de um destes IDs:",
    ),
    "no_event": (
        "I don't see an event at that time in your calendar for the next few days.",
        "Não vejo nenhum evento a essa hora no teu calendário nos próximos dias.",
    ),
    "which_event": (
        "More than one event fits. Tell me which, with its day or title:",
        "Há mais do que um evento. Diz-me qual, com o dia ou o título:",
    ),
    "same_time": (
        "That event is already at that time, so there is nothing to move.",
        "Esse evento já está a essa hora, por isso não há nada a mudar.",
    ),
    "move_unclear": (
        "I could not tell the new time for sure. Say it with am or pm, or in 24-hour time, for "
        "example move my 3pm to 4pm.",
        "Não percebi com certeza a nova hora. Diz com am ou pm, ou em formato 24 horas, por "
        "exemplo muda a reunião das 15h para as 16h.",
    ),
    "move_past": (
        "That new time has already passed. Tell me a time that is still ahead.",
        "Essa nova hora já passou. Diz-me uma hora que ainda esteja por vir.",
    ),
    "already_prepared": (
        "I already prepared that change ({action}) and sent its approval line. If you did not "
        "get it, send /deny {action} and ask again.",
        "Já preparei essa mudança ({action}) e enviei a linha de aprovação. Se não a recebeste, "
        "envia /deny {action} e pede outra vez.",
    ),
    "already_settled": (
        "That change is already {state}; nothing more to do.",
        "Essa mudança já está {state}; não há mais nada a fazer.",
    ),
    "move_blocked": (
        "I could not prepare that change: the calendar connection is not available or the "
        "owner already refused this exact change.",
        "Não consegui preparar essa mudança: a ligação ao calendário não está disponível ou "
        "já recusaste exatamente esta mudança.",
    ),
}


def _t(key: str, language: str, **values: str) -> str:
    english, portuguese = _TEXT[key]
    return (portuguese if language == "pt" else english).format(**values)


def _undo(language: str) -> str:
    return UNDO[1] if language == "pt" else UNDO[0]


# --- time helpers -------------------------------------------------------------------------------


def _anchor(sent_at: datetime) -> TemporalAnchor:
    return TemporalAnchor(
        precision=TemporalPrecision.INSTANT,
        provenance=AnchorProvenance.TRANSPORT_RECEIVED,
        at=sent_at,
        zone=OWNER_TIMEZONE,
    )


def _local_instant(day: date, hour: int, minute: int) -> datetime | None:
    """The UTC instant of a local wall time, or None when the wall time does not exist or happens
    twice that day (25 October 2026 repeats 02:00-02:59): an effect is never aimed at a guess."""
    try:
        naive = datetime.combine(day, time(hour, minute))
        first = naive.replace(tzinfo=_BRUSSELS, fold=0)
        second = naive.replace(tzinfo=_BRUSSELS, fold=1)
        if first.utcoffset() != second.utcoffset():
            return None
        return first.astimezone(UTC)
    except (ValueError, OverflowError):
        return None


def _usable_reminder_time(resolved: ResolvedTime) -> bool:
    """Whether a resolved reminder time can be used as it stands: certain, or uncertain only
    because no am/pm was given for an hour from 07 to 12, which is then that hour. A day with no
    month ("on the 20th") is the next such day for a reminder, which the owner sees in the reply;
    a flight search does not take it (`ChatTools._flight_search` asks for the month)."""
    if not resolved.resolved:
        return False
    reasons = set(resolved.reasons) - {Reason.BARE_DAY_OF_MONTH}
    if not reasons:
        return True
    if reasons != {Reason.AM_PM_UNSPECIFIED} or resolved.start is None:
        return False
    return resolved.start.astimezone(_BRUSSELS).hour in _MORNING_HOURS


def _clock_times(text: str, anchor: TemporalAnchor) -> set[tuple[int, int]] | None:
    """The local (hour, minute) values a time of day can mean ("3pm" is 15:00; a bare "3" is
    03:00 or 15:00), or None when it is not a time of day."""
    resolved = resolve_time(f"today {text}", anchor)
    if not resolved.resolved or resolved.precision is not ResolvedPrecision.INSTANT:
        return None
    if resolved.start is None:
        return None
    local = resolved.start.astimezone(_BRUSSELS)
    if resolved.certain:
        return {(local.hour, local.minute)}
    if set(resolved.reasons) == {Reason.AM_PM_UNSPECIFIED} and 1 <= local.hour <= 12:
        return {(local.hour % 12, local.minute), (local.hour % 12 + 12, local.minute)}
    return None


# --- the service --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Pick:
    """A resolved target, or the question to ask when there is none."""

    obligation: Obligation | None
    ask: NlReply | None = None


class NlActions:
    """Runs a validated intent for the paired owner. Holds the same services the commands hold;
    every method takes the trusted context, and only an owner channel passes it."""

    def __init__(
        self,
        store: Store,
        clock: Clock,
        *,
        owner_id: OwnerId,
        control_connection_id: ConnectionId,
        control_chat_id: str,
        owner_entity: EntityId,
        minimal: bool = False,
        listing: ListingMemory | None = None,
        channel: TrustedChannel = TrustedChannel.OWNER_CHAT,
        sites: SitesService | None = None,
    ) -> None:
        if channel not in (TrustedChannel.OWNER_CHAT, TrustedChannel.CLI):
            raise PaError(ErrorCategory.PERMISSION_DENIED, "this requires an owner channel")
        self._channel = channel  # the Telegram chat, or the John AI CLI (D11.2)
        self._owner_entity = owner_entity
        self._store = store
        self._clock = clock
        self._minimal = minimal
        self._control_connection = control_connection_id
        self._control_chat = control_chat_id
        # The process's one trusted-sites service (its pending codes live in it); None: the
        # plain-language `add_site` action says it is not available here.
        self._sites = sites
        self._listing = TASK_LISTINGS if listing is None else listing
        config = OwnerChannelConfig(
            owner_id=owner_id,
            owner_handle="owner",  # the router matched the real handle; this path has no router
            control_chat_id=control_chat_id,
            control_connection_id=control_connection_id,
        )
        self._handler = OwnerCommandHandler(
            ApprovalService(store),
            OwnerCommandServices(
                store=store,
                feedback=FeedbackService(store, clock),
                channel=config,
                owner_entity=owner_entity,
            ),
            self._listing,
        )
        self._obligations = ObligationService(store)
        self._actions = ActionService(store)
        self._agenda = AgendaReader(store.db)

    @property
    def owner_entity(self) -> EntityId:
        """The owner's own entity: the subject of the facts an owner request records."""
        return self._owner_entity

    # --- entry point ---------------------------------------------------------------------

    def execute(
        self,
        ctx: TrustedContext,
        turn: Turn,
        intent: ValidIntent,
        recent: Sequence[Exchange] = (),
    ) -> NlReply:
        """Run `intent`, which was classified from `turn` (the owner's own message), and return
        the reply. Never raises for a refusal: a refusal is a reply. A bug or a store fault
        propagates to the caller, which answers with a fixed text and tries once more."""
        if ctx.channel is not self._channel:  # the one channel this instance serves
            raise PaError(ErrorCategory.PERMISSION_DENIED, "this requires the owner's own chat")
        language = detect_language(turn.text)
        try:
            match intent.label:
                case IntentLabel.CREATE_TASK:
                    return self._create_task(ctx, turn, intent, language)
                case IntentLabel.DECIDE_TASK | IntentLabel.COMPLETE_TASK:
                    return self._decide_or_complete(ctx, turn, intent, recent, language)
                case IntentLabel.CORRECT:
                    return self._correct(ctx, turn, language)
                case IntentLabel.PAUSE | IntentLabel.RESUME:
                    return self._pause_resume(ctx, turn, intent, language)
                case IntentLabel.CALENDAR_CHANGE:
                    return self._calendar_change(ctx, turn, intent, language)
                case IntentLabel.ADD_SITE:
                    return self._add_site(ctx, turn, language)
                case IntentLabel.UNSUPPORTED:
                    hint = action_hint(turn.text)
                    return NlReply(hint or _t("unsupported", language), "unsupported")
        except PaError as exc:
            return NlReply(_refusal(exc, language), f"refused_{exc.category.value}")
        # `question` is the caller's to answer; it never gets here.
        raise PaError(ErrorCategory.INVALID_INPUT, "this intent is not an action")

    def clarify(self, reason: Clarify, text: str) -> NlReply:
        """One short fixed question, in the language of the owner's message."""
        return NlReply(clarification(reason, text), f"clarify_{reason.value}")

    # --- create ---------------------------------------------------------------------------

    def _create_task(
        self, ctx: TrustedContext, turn: Turn, intent: ValidIntent, language: str
    ) -> NlReply:
        if intent.title is None or intent.when_text is None:
            return self.clarify(Clarify.NEED_WHEN, turn.text)
        title = clean_text(intent.title, MAX_TITLE_CHARS)
        quote = intent.when_text
        if intent.day_text and fold(intent.day_text) not in fold(quote):
            quote = f"{intent.day_text} {quote}"
        sent_at = ensure_utc(turn.created_at)
        resolved = resolve_time(quote, _anchor(sent_at))
        if not _usable_reminder_time(resolved):
            return self.clarify(Clarify.NEED_WHEN, turn.text)
        if _is_past(resolved, sent_at):
            return NlReply(_t("time_passed", language), "clarify_time_passed")
        due = due_window(resolved, quote, deadline=resolved.deadline)
        if resolved.reasons:
            # A bare hour read as itself: the due is kept certain so the reminder lands on it,
            # and the reply names the time that was understood.
            due = due.model_copy(update={"uncertain": False})
        now = self._clock.now()
        created = self._obligations.create_owner_authored(
            ctx,
            connection_id=self._control_connection,
            chat_id=self._control_chat,
            message_id=turn.provider_message_id or f"turn_{turn.seq}",
            title=title,
            due=due,
            at=turn.created_at,
            now=now,
        )
        obligation = created.obligation
        oid = obligation.obligation_id
        when = due_text(obligation.due)
        what = "" if self._minimal else f": {clean_line(obligation.title, 120)}"
        if created.created:
            if language == "pt":
                text = (
                    f"Feito, vou lembrar-te{what}. Para {when}. ID {oid}. "
                    f"Para desfazer, envia /dismiss {oid}."
                )
            else:
                text = (
                    f"Done, I'll remind you{what}. Due {when}. ID {oid}. "
                    f"To take it back, send /dismiss {oid}."
                )
        elif language == "pt":
            text = f"Isso já está registado como {oid} (para {when}); não criei outro."
        else:
            text = f"That is already set up as {oid} (due {when}); I did not create another."
        return NlReply(text, "created" if created.created else "duplicate", (f"obligation:{oid}",))

    # --- a trusted site --------------------------------------------------------------------

    def _add_site(self, ctx: TrustedContext, turn: Turn, language: str) -> NlReply:
        """Propose the one web address the owner wrote. Nothing is registered here: the proposal
        is the service's, held under a one-use code that only `/sites confirm` redeems. A message
        with no address or with several asks which; the model never supplied either."""
        if self._sites is None:
            return NlReply(_t("no_sites", language), "unsupported")
        found = addresses_in(turn.text)
        if len(found) != 1:
            return self.clarify(Clarify.NEED_SITE, turn.text)
        caller = SitesCaller(ctx, self._control_chat)
        try:
            proposal = self._sites.add(caller, found[0])
        except PaError as exc:
            # The service words its own refusals: fixed sentences that never echo the address.
            return NlReply(exc.failure.message, f"refused_{exc.category.value}")
        text = _t("site_proposal", language, proposal=proposal.text)
        # The conversation keeps the proposal without the line that holds the code.
        kept = proposal.text.partition("\nConfirm within")[0]
        return NlReply(
            text,
            "site_proposed",
            log_text=_t("site_proposal", language, proposal=kept),
            template=SITES_PROPOSAL_TEMPLATE,
        )

    # --- accept, dismiss, done ------------------------------------------------------------

    def _decide_or_complete(
        self,
        ctx: TrustedContext,
        turn: Turn,
        intent: ValidIntent,
        recent: Sequence[Exchange],
        language: str,
    ) -> NlReply:
        if intent.label is IntentLabel.COMPLETE_TASK:
            kind = ObligationDecisionKind.COMPLETE
        else:
            kind = (
                ObligationDecisionKind.ACCEPT
                if intent.decision == "accept"
                else ObligationDecisionKind.DISMISS
            )
        now = self._clock.now()
        pick = self._pick(ctx, turn, intent, kind, recent, now, language)
        if pick.obligation is None:
            return pick.ask or NlReply(_t("no_candidates", language), "no_candidates")
        obligation = pick.obligation
        decision = ObligationDecision(
            owner_id=ctx.owner_id,
            kind=kind,
            channel=self._channel,
            provider_message_id=turn.provider_message_id or f"turn_{turn.seq}",
            received_at=now,
            obligation_id=obligation.obligation_id,
        )
        result: CommandResult = self._handler.decide(ctx, decision, now)
        oid = obligation.obligation_id
        about = "" if self._minimal else f" ({clean_line(obligation.title, 100)})"
        hint = ""
        if result.executed and kind is ObligationDecisionKind.ACCEPT:
            hint = (
                f" Marca como concluída com /done {oid} quando terminares."
                if language == "pt"
                else f" Mark it done with /done {oid} when it is finished."
            )
        elif result.executed:
            # Dismiss and done cannot be taken back, so no undo is promised; /tasks shows the
            # state as it is now.
            hint = (
                " /tasks mostra o estado atual."
                if language == "pt"
                else " /tasks shows the new state."
            )
        outcome = "decided" if result.executed else "unchanged"
        return NlReply(f"{result.reply}{about}{hint}", outcome, (f"obligation:{oid}",))

    def _pick(
        self,
        ctx: TrustedContext,
        turn: Turn,
        intent: ValidIntent,
        kind: ObligationDecisionKind,
        recent: Sequence[Exchange],
        now: datetime,
        language: str,
    ) -> _Pick:
        """Resolve the message's target to one obligation of this owner, or the question to ask.

        Order: an ID typed in the message (checked against the owner's own, whatever its state:
        the command then says why it cannot act), an ordinal against the last listing (when
        title words are given too, both must name the same task), the words of a title, the one
        task John's last replies named, and the single candidate when the message points at it
        ("that", "it", "esse"). Several named tasks, or a lone candidate nobody pointed at, are a
        question: accept, dismiss and done have no undo, so nothing is guessed."""
        everything = self._obligations.list_obligations(ctx)
        by_id = {o.obligation_id: o for o in everything}
        typed = _OBLIGATION_ID.search(turn.text)
        if typed is not None:
            found = by_id.get(ObligationId(typed.group(0)))
            return _Pick(found, None if found else NlReply(_t("no_candidates", language), "none"))
        wanted = (
            {ObligationState.PROPOSED}
            if kind in {ObligationDecisionKind.ACCEPT, ObligationDecisionKind.DISMISS}
            else COMPLETABLE_STATES
        )
        candidates = [o for o in everything if o.state in wanted]
        if not candidates:
            return _Pick(None, NlReply(_t("no_candidates", language), "no_candidates"))
        words = {w for w in _WORD.findall(fold(intent.target_text or "")) if w not in _FILLER}
        hits = (
            [o for o in candidates if words <= set(_WORD.findall(fold(o.title)))] if words else []
        )
        if intent.ordinal is not None:
            listing = self._listing.recall(ctx.owner_id, now)
            ids = (
                ()
                if listing is None
                else listing.proposed_ids
                if wanted == {ObligationState.PROPOSED}
                else listing.open_ids
            )
            chosen = None
            if 1 <= intent.ordinal <= len(ids) and ObligationId(ids[intent.ordinal - 1]) in by_id:
                chosen = by_id[ObligationId(ids[intent.ordinal - 1])]
            if chosen is None or chosen not in candidates:
                return _Pick(None, self._which(candidates, kind, language))
            if words and chosen not in hits:
                # The ordinal and the title words point at different tasks: the owner is asked.
                return _Pick(None, self._which([chosen, *hits], kind, language))
            return _Pick(chosen)
        if words:
            if len(hits) == 1:
                return _Pick(hits[0])
            return _Pick(None, self._which(hits or candidates, kind, language))
        cited = set(_last_named(recent))
        named = [c for c in candidates if c.obligation_id in cited]
        if len(named) == 1:
            return _Pick(named[0])
        if len(named) > 1:
            # John's last replies cited several open tasks: "it" could be any of them.
            return _Pick(None, self._which(named, kind, language))
        if len(candidates) == 1 and _points_at_it(turn.text):
            return _Pick(candidates[0])
        return _Pick(None, self._which(candidates, kind, language))

    def _which(
        self, candidates: Sequence[Obligation], kind: ObligationDecisionKind, language: str
    ) -> NlReply:
        """Ask which one, listing the candidates by ID (and title unless replies are minimal)."""
        verb = kind.value if kind is not ObligationDecisionKind.COMPLETE else "done"
        lines = [_t("which", language, example=f"/{verb} {candidates[0].obligation_id}")]
        for obligation in candidates[:MAX_CANDIDATES_SHOWN]:
            title = "" if self._minimal else f" {clean_line(obligation.title, 60)} -"
            lines.append(f"{obligation.obligation_id}{title} due {due_text(obligation.due)}")
        if len(candidates) > MAX_CANDIDATES_SHOWN:
            lines.append(f"+{len(candidates) - MAX_CANDIDATES_SHOWN} more")
        return NlReply("\n".join(lines), "which")

    # --- correct --------------------------------------------------------------------------

    def _correct(self, ctx: TrustedContext, turn: Turn, language: str) -> NlReply:
        text = clean_text(turn.text, MAX_CORRECTION_CHARS)
        result = self._handler.correct_text(
            ctx, text, turn.provider_message_id or f"turn_{turn.seq}", ensure_utc(turn.created_at)
        )
        return NlReply(f"{result.reply} {_undo(language)}", "corrected")

    # --- pause and resume -----------------------------------------------------------------

    def _pause_resume(
        self, ctx: TrustedContext, turn: Turn, intent: ValidIntent, language: str
    ) -> NlReply:
        pausing = intent.label is IntentLabel.PAUSE
        verb = "pause" if pausing else "resume"
        wanted_state = ConnectionState.ACTIVE if pausing else ConnectionState.PAUSED
        target = ConnectionState.PAUSED if pausing else ConnectionState.ACTIVE
        words = set(_TOKEN.findall(fold(intent.target_text or "")))
        connections = self._store.connections.list_connections(ctx)
        matching = [c for c in connections if _is_source(c, words)]
        for connection in matching:
            if connection.connection_id == self._control_connection:
                return NlReply(
                    _t("control_source", language, id=connection.connection_id), "control_source"
                )
        usable = [c for c in matching if c.state is wanted_state]
        if not usable:
            return NlReply(_t("no_source", language, verb=verb), "no_source")
        if len(usable) > 1:
            lines = [_t("which_source", language, verb=verb)]
            lines += [f"{c.connection_id} ({c.provider})" for c in usable[:MAX_CANDIDATES_SHOWN]]
            return NlReply("\n".join(lines), "which_source")
        result = self._handler.set_connection_state(
            ctx, usable[0].connection_id, target, self._clock.now()
        )
        return NlReply(f"{result.reply} {_undo(language)}", "paused" if pausing else "resumed")

    # --- calendar: prepare a move for approval -----------------------------------------------

    def _calendar_change(
        self, ctx: TrustedContext, turn: Turn, intent: ValidIntent, language: str
    ) -> NlReply:
        if intent.when_text is None or (intent.old_when_text is None and not intent.target_text):
            return self.clarify(Clarify.NEED_EVENT, turn.text)
        sent_at = ensure_utc(turn.created_at)
        anchor = _anchor(sent_at)
        # The new time: a full date and time ("tomorrow 5pm") or a time of day on the event's day.
        new_full = resolve_time(intent.when_text, anchor)
        new_day: date | None = None
        new_times: set[tuple[int, int]] | None
        if new_full.resolved and new_full.precision is ResolvedPrecision.INSTANT:
            if not new_full.certain or new_full.start is None:
                return NlReply(_t("move_unclear", language), "clarify_move_time")
            local = new_full.start.astimezone(_BRUSSELS)
            new_day, new_times = local.date(), {(local.hour, local.minute)}
        else:
            new_times = _clock_times(intent.when_text, anchor)
        if not new_times or len(new_times) != 1:
            return NlReply(_t("move_unclear", language), "clarify_move_time")
        (new_hour, new_minute) = next(iter(new_times))

        day = self._named_day(intent, anchor)
        old_times = (
            None if intent.old_when_text is None else _clock_times(intent.old_when_text, anchor)
        )
        if intent.old_when_text is not None and old_times is None:
            old_full = resolve_time(intent.old_when_text, anchor)
            if old_full.resolved and old_full.precision is ResolvedPrecision.INSTANT:
                if old_full.start is None:
                    return self.clarify(Clarify.NEED_EVENT, turn.text)
                local_old = old_full.start.astimezone(_BRUSSELS)
                day, old_times = local_old.date(), {(local_old.hour, local_old.minute)}
        if intent.old_when_text is not None and not old_times:
            return self.clarify(Clarify.NEED_EVENT, turn.text)

        first = sent_at.astimezone(_BRUSSELS).date()
        window_start = local_day_start(first)
        window_end = local_day_start(first + timedelta(days=SEARCH_DAYS))
        found = self._agenda.events(ctx, window_start, window_end).events
        title_words = {w for w in _WORD.findall(fold(intent.target_text or "")) if w not in _FILLER}
        hits = [
            e
            for e in found
            if not e.all_day
            and e.start > sent_at
            and (day is None or e.start.astimezone(_BRUSSELS).date() == day)
            and (
                old_times is None
                or (
                    e.start.astimezone(_BRUSSELS).hour,
                    e.start.astimezone(_BRUSSELS).minute,
                )
                in old_times
            )
            and (not title_words or title_words <= set(_WORD.findall(fold(e.title))))
        ]
        if not hits:
            return NlReply(_t("no_event", language), "no_event")
        if len(hits) > 1:
            lines = [_t("which_event", language)]
            for event in hits[:MAX_CANDIDATES_SHOWN]:
                title = "" if self._minimal else f" {clean_line(event.title, 60)}"
                lines.append(f"{local_time(event.start)}{title}")
            return NlReply("\n".join(lines), "which_event")
        event = hits[0]
        target_day = new_day or event.start.astimezone(_BRUSSELS).date()
        new_start = _local_instant(target_day, new_hour, new_minute)
        if new_start is None:
            return NlReply(_t("move_unclear", language), "clarify_move_time")
        if new_start <= sent_at:
            return NlReply(_t("move_past", language), "clarify_move_past")
        if new_start == event.start:
            return NlReply(_t("same_time", language), "same_time")
        return self._propose_move(ctx, turn, event, new_start, language)

    @staticmethod
    def _named_day(intent: ValidIntent, anchor: TemporalAnchor) -> date | None:
        """The one local day the owner named ("tomorrow"), or None when no day was named or the
        words do not name exactly one day."""
        if not intent.day_text:
            return None
        resolved = resolve_time(intent.day_text, anchor)
        if (
            resolved.resolved
            and resolved.precision is ResolvedPrecision.DAY
            and resolved.start_day is not None
            and resolved.end_day == resolved.start_day + timedelta(days=1)
        ):
            return resolved.start_day
        return None

    def _propose_move(
        self,
        ctx: TrustedContext,
        turn: Turn,
        event: AgendaEvent,
        new_start: datetime,
        language: str,
    ) -> NlReply:
        """Propose moving `event`, found in the owner's own calendar, to `new_start` (same
        length). The provider IDs and the ETag are read from the stored event, never from the
        model or from the message. The proposal is typed, hashed and awaits the owner's exact
        approval; nothing is sent."""
        with self._store.db.reader() as conn:
            row = conn.execute(
                "SELECT provider_id, revision, resource_id, connection_id FROM source_events"
                " WHERE owner_id = ? AND event_id = ? AND retention = 'retained'",
                (ctx.owner_id, event.event_id),
            ).fetchone()
        if row is None:
            return NlReply(_t("no_event", language), "no_event")
        spec = spec_for(CapabilityId.CALENDAR_MOVE_EVENT)
        new_end = new_start + (event.end - event.start)
        try:
            payload = ActionPayload(
                owner_id=ctx.owner_id,
                capability=CapabilityId.CALENDAR_MOVE_EVENT,
                capability_version=spec.capability_version,
                payload_schema_version=spec.payload_schema_version,
                target=row["resource_id"],
                arguments={
                    "calendar_id": row["resource_id"],
                    "event_id": row["provider_id"],
                    "etag": row["revision"],
                    "start": to_text(new_start),
                    "end": to_text(new_end),
                },
                policy_revision=POLICY_REVISION,
            )
            proposed = self._actions.propose(
                ctx,
                payload,
                # The message names the proposal: this message again finds this proposal, and a
                # later request for the same move is a new one with its own nonce.
                intent_key=(
                    f"nl_move:{self._control_connection}:{turn.provider_message_id or turn.seq}:"
                    f"{row['provider_id']}:{row['revision']}"
                ),
                now=self._clock.now(),
                target_connection_id=ConnectionId(row["connection_id"]),
            )
        except (ValidationError, ValueError):
            return NlReply(_t("move_blocked", language), "move_blocked")
        except PaError as exc:
            if exc.category in {
                ErrorCategory.SOURCE_UNAVAILABLE,
                ErrorCategory.PERMISSION_DENIED,
                ErrorCategory.AMBIGUOUS,
                ErrorCategory.INVALID_INPUT,
            }:
                return NlReply(_t("move_blocked", language), "move_blocked")
            raise
        return self.proposal_reply(
            proposed, language, what="a calendar move", outcome="move_proposed"
        )

    def proposal_reply(
        self,
        proposed: ProposedAction,
        language: str,
        *,
        what: str,
        outcome: str,
        notes: Sequence[str] = (),
        footer: str = "",
    ) -> NlReply:
        """The reply to a proposal that code just made: the exact approval request, or the fixed
        sentence when the proposal already existed (its one-use nonce is shown once, by the call
        that created it). `notes` are lines of code-read facts shown above the request;
        `footer` is fixed text below it. The conversation log keeps everything but the nonce."""
        action_id = proposed.proposal.action_id
        if proposed.nonce is None:
            if proposed.state is ActionState.AWAITING_APPROVAL:
                return NlReply(
                    _t("already_prepared", language, action=action_id), "already_prepared"
                )
            return NlReply(
                _t("already_settled", language, state=proposed.state.value), "already_settled"
            )
        request = render_approval_request(
            action_id=action_id,
            payload_hash=proposed.proposal.payload_hash,
            nonce=proposed.nonce,
            preview=proposed.proposal.preview,
            expires_at=proposed.proposal.expires_at,
        )
        intro = (
            "Prepared, nothing has changed yet. To go ahead, send the approval line below "
            'exactly; "yes" is not enough.\n'
            if language != "pt"
            else "Preparado, ainda nada mudou. Para avançar, envia exatamente a linha de "
            'aprovação abaixo; "sim" não chega.\n'
        )
        middle = "".join(f"{note}\n" for note in notes)
        # The footer is above the request: the request's own three lines (Valid until, Approve,
        # Deny) must end the text, because only that shape is marked as a command to copy.
        above = f"{footer}\n" if footer else ""
        kept = f"Prepared {what} for approval: {proposed.proposal.preview} (action {action_id})."
        return NlReply(
            intro + middle + above + request, outcome, log_text=kept, template=APPROVAL_TEMPLATE
        )

    def list_tasks(self, ctx: TrustedContext, turn: Turn) -> NlReply:
        """The same list `/tasks` shows, as a reply (and remembered, so "the second one" means
        the second line of it)."""
        if ctx.channel is not self._channel:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "this requires the owner's own chat")
        now = self._clock.now()
        command = OwnerCommand(
            owner_id=ctx.owner_id,
            kind=OwnerCommandKind.TASKS,
            channel=self._channel,
            provider_message_id=turn.provider_message_id or f"turn_{turn.seq}",
            received_at=now,
        )
        text = self._handler.handle(ctx, command, now).reply
        listing = self._listing.recall(ctx.owner_id, now)
        ids = () if listing is None else (*listing.open_ids, *listing.proposed_ids)
        # Task titles can quote third-party text, so the stored reply cites every task it lists
        # (erasing a source scrubs the reply) and keeps no title: counts only.
        kept = (
            "Showed the task list."
            if listing is None
            else f"Showed {len(listing.open_ids)} open and {len(listing.proposed_ids)} proposed "
            "tasks."
        )
        return NlReply(
            text, "listed", tuple(f"obligation:{i}" for i in ids[:MAX_LISTED_CITES]), kept
        )

    @property
    def obligations(self) -> ObligationService:
        return self._obligations

    @property
    def control_connection(self) -> ConnectionId:
        return self._control_connection

    @property
    def control_chat(self) -> str:
        return self._control_chat

    @property
    def minimal(self) -> bool:
        """Replies carry IDs and times only, no titles (`PA_TELEGRAM_MINIMAL_REPLIES`)."""
        return self._minimal


# --- small pure helpers ------------------------------------------------------------------------

# Words that do not identify a task, event or source on their own.
_FILLER = frozenset(
    {
        "the", "that", "this", "those", "task", "tasks", "one", "ones", "thing", "item",
        "reminder", "event", "meeting", "its", "for", "and", "with", "from", "about", "please",
        "john", "first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth",
        "ninth", "last", "number", "primeiro", "primeira", "segundo", "segunda", "terceiro",
        "terceira", "quarto", "quinto", "sexto", "setimo", "oitavo", "nono", "ultimo", "ultima",
        "numero", "tarefa", "tarefas", "esse", "essa", "isso", "este", "esta", "isto", "aquela",
        "aquele", "lembrete", "reuniao", "evento", "para", "com", "pelo", "pela", "dos", "das",
        "uma", "uns",
    }
)  # fmt: skip


def _is_past(resolved: ResolvedTime, sent_at: datetime) -> bool:
    """Whether a resolved reminder time is already behind the message that asked for it."""
    if resolved.precision is ResolvedPrecision.INSTANT and resolved.start is not None:
        return resolved.start <= sent_at
    if resolved.deadline and resolved.due_at is not None:
        return resolved.due_at <= sent_at
    if resolved.start_day is not None:
        return resolved.start_day < sent_at.astimezone(_BRUSSELS).date()
    return False


# Words that point at one thing already in view; a bare "dismiss the task" does not.
_POINTERS = frozenset(
    {"that", "it", "this", "those", "esse", "essa", "isso", "este", "esta", "isto", "aquele",
     "aquela", "aquilo"}
)  # fmt: skip


def _points_at_it(text: str) -> bool:
    """Whether the message has a demonstrative, so that its one candidate can be the referent."""
    return any(word in _POINTERS for word in _WORD_ANY.findall(fold(text)))


def _last_named(recent: Sequence[Exchange]) -> list[str]:
    """Obligation IDs John's last replies were about, newest first (`obligation:<id>` refs)."""
    out: list[str] = []
    for exchange in reversed(list(recent)[-RECENT_REPLIES:]):
        if exchange.reply is None:
            continue
        for ref in exchange.reply.cited:
            kind, _, ident = ref.partition(":")
            if kind == "obligation" and ident not in out:
                out.append(ident)
    return out


_SOURCE_WORDS = {
    "calendar": ("calendar",),
    "agenda": ("calendar",),
    "calendario": ("calendar",),
    "email": ("gmail", "mail"),
    "emails": ("gmail", "mail"),
    "mail": ("gmail", "mail"),
    "gmail": ("gmail",),
    "inbox": ("gmail",),
    "whatsapp": ("whatsapp",),
    "telegram": ("telegram",),
}


def _is_source(connection: Connection, words: set[str]) -> bool:
    """Whether the words name this connection: its exact ID, or a source word for its provider."""
    provider = fold(connection.provider)
    if any(w == fold(str(connection.connection_id)) for w in words):
        return True
    return any(part in provider for word in words for part in _SOURCE_WORDS.get(word, ()) if word)


def _refusal(exc: PaError, language: str) -> str:
    """Fixed text for a refusal of the underlying service; nothing of the exception is echoed."""
    if exc.category is ErrorCategory.STALE_REVISION:
        return _t("stale", language)
    if exc.category is ErrorCategory.INVALID_INPUT:
        return _t("refused", language)
    return _t("failed", language)


__all__ = ["MAX_CANDIDATES_SHOWN", "NlActions", "NlReply"]

"""A lived-in synthetic world for trying the real app by hand and in tests (DEV-SEED).

`seed(work_dir, now)` builds `work_dir/pa.db` with about ten weeks of history ending at `now`, for
an invented student owner. Everything goes through the code paths the runtime uses wherever one
exists:

* WhatsApp, Gmail and Google Calendar sources stage and publish through `SyncRunner` (the real
  staging, cursor and sync-health bookkeeping), then the real window intake, the real triage job
  with a scripted `FunctionModel` (one answer per message, looked up by the message's text) and the
  real fact-publishing linker, then the real chat digest with its own scripted answers.
* Calendar events are rendered the way the calendar adapter renders them and projected by the real
  job materialization, so Today shows the class rhythm.
* Task changes go through `ObligationService` (accept, reject, done, dismiss, wait, resume),
  `StepService` and `PreparationService`; a deleted source message is a real provider delete that
  the retraction path turns into `waiting_user`; reminders go out through `deliver_due_reminders`
  to the fake owner channel; calendar moves are proposed, approved or denied and dispatched by
  `dispatch_approved` to the fake calendar, so the receipts are real.
* Owner chat turns, notes (with supersessions) and facts (with a supersession) go through
  `ConversationLog`, `OwnerNotes` and `FactService`; one chat is forgotten with the real erasure.

Written directly, because no service makes them: the one `blocked` transition (no code path moves a
task to `blocked`), and the run rows of the roles that would need a live agent loop (chat,
specialist, briefer, planner, owner facts) through `RunRepository.record`.

Every name, number, company, address and message is invented. Deterministic for a given `now`
(row IDs are random, contents and counts are not). No model, no network.
"""

from __future__ import annotations

import contextlib
import json
import os
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage

from pa.actions.adapters import FakeCalendar, FakeOwnerChannel
from pa.actions.approvals import ApprovalService
from pa.actions.calendar_events import calendar_create_payload
from pa.actions.policy import POLICY_REVISION, spec_for
from pa.actions.proposals import ActionService, ProposedAction
from pa.agents.roles import ROLE_CARDS
from pa.appserver.approve import ApprovalDeps
from pa.appserver.auth import Sessions
from pa.appserver.chat import ChatDeps, InterfaceConnection, InterfaceState
from pa.appserver.codes import AnsweredRecords, AppCodes
from pa.appserver.confirm import ConfirmDeps
from pa.appserver.views import ViewDeps
from pa.channel.api_commands import CommandRunner
from pa.channel.held_changes import ConfirmationDesk
from pa.channel.interface_approvals import InterfaceApprovals
from pa.channel.notifications import deliver_due_reminders
from pa.channel.skill_confirm import SkillUndos
from pa.channel.tools_commands import ToolsService
from pa.connectors.calendar import CalendarEvent, CalendarPerson, render_body
from pa.connectors.fake_calendar import timed
from pa.connectors.sync import SyncRunner
from pa.core.canonical import content_hash, payload_hash
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, EpisodeId, EventId, ObligationId, OwnerId, RunId
from pa.core.models import (
    ActionPayload,
    AnchorProvenance,
    ApprovalDecision,
    ApprovalDecisionKind,
    CapabilityId,
    Connection,
    ConnectionState,
    EventKind,
    EvidenceRef,
    FactAuthority,
    FactDelta,
    FactOperation,
    Money,
    ObligationKind,
    ObligationState,
    PreparationRequest,
    ProposalOrigin,
    ProviderPage,
    RevisionAuthority,
    RunOutcome,
    RunStatus,
    RuntimeMode,
    SourceEvent,
    StagedEvent,
    StepState,
    SyncBatch,
    TemporalAnchor,
    TemporalPrecision,
    TimeWindow,
    TransitionCommand,
    TriageExtraction,
    TrustedChannel,
    TrustedContext,
    WindowLimits,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, Failure, PaError
from pa.db.codec import from_text, to_text
from pa.db.obligations import ObligationRepository
from pa.db.runs import EpisodeRepository, RunRepository
from pa.db.store import Store, open_store
from pa.db.windows import WindowRepository
from pa.ingest.digest import digest_next_window
from pa.ingest.publication import FactPublishingLinker, seed_fixture_owner
from pa.ingest.triage_job import process_triage_jobs
from pa.memory.conversation import APP_CHAT_ID, ConversationLog
from pa.memory.facts import FactService
from pa.memory.notes import NoteKind, NoteSource, OwnerNotes
from pa.obligations.preparations import PreparationService
from pa.obligations.service import ObligationService
from pa.obligations.steps import StepService
from pa.ops.config import Settings
from pa.ops.forget_preview import ChatRef, erase_chat_checked
from pa.ops.prepare import dispatch_approved
from pa.ops.run_status import RuntimeView
from pa.ops.source_admin import SourceActions
from pa.web.commands import SitesService
from pa.web.registry import SiteRegistry

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")

ZONE = ZoneInfo("Europe/Brussels")
OWNER = OwnerId("owner_seed")
OWNER_NAME = "Inês Vandamme"  # invented; the notes and messages call her Inês
WA = ConnectionId("conn_seed_whatsapp")
MAIL = ConnectionId("conn_seed_gmail")
CAL = ConnectionId("conn_seed_calendar")
CONTROL = ConnectionId("conn_seed_control")
CONTROL_CHAT = "tg_seed_owner"
CONTROL_HANDLE = "tg_seed_owner_handle"
CALENDAR_ID = "cal_primary"
ME = "wa_seed_owner"  # the owner's WhatsApp handle
ME_MAIL = "ines.vandamme@student.example.org"
FAMILY = "chat_familia"
FRIENDS = "chat_friends_ghent"
CLASS = "chat_ml_class"
FLAT = "chat_flat_leiezicht"
OLD_FLAT = "chat_old_flat"  # the chat the owner forgets
WORKER = "seed_worker"
HISTORY_DAYS = 70
_DIGEST_MARK = "# Digest"


def fixture_ctx() -> TrustedContext:
    return issue_trusted_context(OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)


def owner_ctx(channel: TrustedChannel = TrustedChannel.CLI) -> TrustedContext:
    return issue_trusted_context(OWNER, channel, RuntimeMode.FIXTURE)


def settings_for(work: Path) -> Settings:
    return Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue] - a runtime-only argument
        mode=RuntimeMode.FIXTURE,
        data_dir=work / "data",
        app_enabled=True,
    )


def role_names() -> dict[str, str]:
    """What the runtime gives the agents view: prompt version -> role name."""
    return {card.prompt_version: card.role.value for card in ROLE_CARDS.values()}


# --- the script ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Msg:
    at: datetime
    src: str  # "wa" or "mail"
    chat: str
    sender: str
    text: str
    key: str | None = None  # the task this message creates or links to
    x: TriageExtraction | None = None
    digest: tuple[dict[str, Any], ...] = ()
    pid: str = ""


@dataclass(frozen=True)
class Fate:
    at: datetime
    op: str
    key: str
    arg: Any = None


_NONE = TriageExtraction(
    kind=ObligationKind.OTHER,
    commitment="none",  # pyright: ignore[reportArgumentType] - validated into the enum
    owner_must_act=False,
    when_quote=None,
    destination_quote=None,
    origin_airport_quote=None,
    title="Nothing to do",
)

_PT = "janeiro fevereiro março abril maio junho julho agosto setembro outubro novembro dezembro"
_EN = "January February March April May June July August September October November December"


def _pt(d: date) -> str:
    return f"{d.day} de {_PT.split()[d.month - 1]}"


def _en(d: date) -> str:
    return f"{d.day} {_EN.split()[d.month - 1]}"


def _nl(d: date) -> str:
    return f"{d.day}/{d.month}"


def _x(
    kind: str, commit: str, title: str, when: str | None = None, *, act: bool = True
) -> TriageExtraction:
    return TriageExtraction.model_validate(
        {
            "kind": kind,
            "commitment": commit,
            "owner_must_act": act,
            "when_quote": when,
            "destination_quote": None,
            "origin_airport_quote": None,
            "title": title,
        }
    )


def script(now: datetime) -> tuple[list[Msg], list[Fate]]:
    """Every message and every later change, all placed relative to `now`."""
    today = now.astimezone(ZONE).date()

    def d(n: int) -> date:
        return today + timedelta(days=n)

    def at(ago: int, hour: float) -> datetime:
        local = datetime.combine(d(-ago), time(int(hour), round(hour % 1 * 60)), tzinfo=ZONE)
        return min(local.astimezone(UTC), now - timedelta(minutes=30))

    msgs: list[Msg] = []
    fates: list[Fate] = []

    def wa(ago: int, hour: float, chat: str, sender: str, text: str, **kw: Any) -> None:
        msgs.append(Msg(at(ago, hour), "wa", chat, sender, text, **kw))

    def mail(ago: int, hour: float, sender: str, text: str, **kw: Any) -> None:
        msgs.append(Msg(at(ago, hour), "mail", f"thread_{len(msgs):03d}", sender, text, **kw))

    def fate(ago: int, hour: float, op: str, key: str, arg: Any = None) -> None:
        fates.append(Fate(at(ago, hour), op, key, arg))

    mum, avo, jonas, elif_, pieter = (
        "wa_teresa",
        "wa_avo_lurdes",
        "wa_jonas",
        "wa_elif",
        "wa_pieter",
    )
    # ---- travel ----
    q = "Natal"
    wa(
        64,
        19.5,
        FAMILY,
        mum,
        "Inês, vens cá a casa no Natal? A avó já está a perguntar.",
        key="t_xmas",
        x=_x("travel", "invited", "Travel home to Porto for Christmas", q),
        digest=({"kind": "person", "text": "Teresa", "relation": "family", "messages": [1]},),
    )
    wa(
        64,
        20.0,
        FAMILY,
        ME,
        "Sim mãe, vou no Natal! Chego por volta do dia 19, depois dos exames.",
        key="t_xmas",
        x=_x("travel", "confirmed", "Travel home to Porto for Christmas", q),
        digest=(
            {
                "kind": "plan",
                "text": "Natal em casa no Porto",
                "when": "Natal",
                "with_whom": "Teresa",
                "messages": [1],
            },
        ),
    )
    fate(1, 21.0, "step", "t_xmas", "Check flights from Brussels or Charleroi to Porto")
    fate(1, 21.1, "step", "t_xmas", "Ask Jonas to water the plants while I am away")
    fate(0, 9.0, "step_done", "t_xmas", 1)
    fate(0, 9.2, "prepare", "t_xmas")

    wa(
        55,
        18.0,
        FRIENDS,
        jonas,
        "Lisbon weekend on " + _en(d(-41)) + "? Cheap flights, I checked.",
        key="t_lisbon",
        x=_x("travel", "invited", "Weekend in Lisbon with Jonas", _en(d(-41))),
    )
    wa(
        55,
        18.2,
        FRIENDS,
        ME,
        "Yes! I'm in for " + _en(d(-41)) + ", I'll book my seat tonight.",
        key="t_lisbon",
        x=_x("travel", "confirmed", "Weekend in Lisbon with Jonas", _en(d(-41))),
    )
    fate(40, 22.0, "done", "t_lisbon")

    mail(
        30,
        11.0,
        "events@hackfest.example.net",
        f"Subject: Hackfest Amsterdam\n\nYour team spot for Hackfest Amsterdam on {_en(d(12))}"
        " is reserved. Please confirm your travel by replying to this mail.",
        key="t_amsterdam",
        x=_x("travel", "invited", "Travel to Hackfest Amsterdam", _en(d(12))),
    )
    fate(29, 9.0, "accept", "t_amsterdam")
    fate(20, 10.0, "wait", "t_amsterdam", 7)

    wa(
        9,
        21.0,
        FRIENDS,
        pieter,
        f"Skiën in de krokusvakantie? We vertrekken op {_nl(d(75))}!",
        key="t_ski",
        x=_x("travel", "invited", "Ski trip with Pieter", _nl(d(75))),
    )
    wa(
        3,
        19.0,
        FAMILY,
        mum,
        "E na Páscoa, vens também? Diz-me quando souberes.",
        key="t_easter",
        x=_x("travel", "invited", "Travel home for Easter", "Páscoa"),
    )
    wa(
        47,
        12.0,
        FRIENDS,
        jonas,
        "Brussels design festival on " + _en(d(-35)) + ", want to come?",
        key="t_festival",
        x=_x("travel", "invited", "Brussels design festival", _en(d(-35))),
    )
    fate(46, 9.0, "reject", "t_festival")
    wa(
        26,
        20.0,
        FRIENDS,
        ME,
        f"I'll take the train to Brussels on {_en(d(-12))} for the museum day.",
        key="t_brussels",
        x=_x("travel", "confirmed", "Museum day in Brussels", _en(d(-12))),
    )
    wa(
        14,
        20.0,
        FRIENDS,
        ME,
        f"Cancel the Brussels trip on {_en(d(-12))}, the museum is closed.",
        key="t_brussels",
        x=_x("travel", "cancelled", "Museum day in Brussels", _en(d(-12))),
    )

    # ---- bills ----
    mail(
        45,
        8.0,
        "billing@ritmo-telecom.example.com",
        "Subject: Your Ritmo Telecom invoice\n\n"
        f"Invoice RT-48213 for EUR 24.99 is due on {_en(d(-31))}.",
        key="b_phone",
        x=_x("bill", "invited", "Pay the Ritmo Telecom invoice", _en(d(-31))),
    )
    fate(44, 19.0, "accept", "b_phone")
    fate(33, 20.0, "done", "b_phone")
    mail(
        12,
        9.0,
        "verhuur@leiezicht-wonen.example.be",
        f"Onderwerp: Huur december\n\nBeste Inês, de huur van EUR 465 voor december is te betalen"
        f" vóór {_nl(d(3))}. Met vriendelijke groeten, Leiezicht Wonen.",
        key="b_rent",
        x=_x("bill", "invited", "Pay December rent to Leiezicht Wonen", _nl(d(3))),
    )
    fate(11, 18.0, "accept", "b_rent")
    mail(
        25,
        9.0,
        "klanten@helder-energie.example.be",
        "Onderwerp: Herinnering factuur\n\n"
        f"Uw energiefactuur van EUR 61,30 vervalt op {_nl(d(-3))}.",
        key="b_energy",
        x=_x("bill", "invited", "Pay the Helder Energie bill", _nl(d(-3))),
    )
    fate(24, 20.0, "accept", "b_energy")
    mail(
        38,
        7.5,
        "members@fitlab-gent.example.com",
        "Subject: Membership renewal\n\n"
        f"Your FitLab membership renews on {_en(d(-20))} for EUR 29.",
        key="b_gym",
        x=_x("bill", "invited", "Renew the FitLab membership", _en(d(-20))),
    )
    fate(37, 21.0, "accept", "b_gym")
    fate(30, 21.0, "dismiss", "b_gym")
    mail(
        21,
        10.0,
        "apoio@seguro-estudante.example.pt",
        f"Assunto: Seguro escolar\n\nO pagamento do seguro escolar (EUR 38) vence a {_pt(d(9))}.",
        key="b_insurance",
        x=_x("bill", "invited", "Pay the student insurance", _pt(d(9))),
    )
    fate(20, 19.0, "accept", "b_insurance")
    fate(15, 19.0, "wait", "b_insurance", 10)
    mail(
        50,
        9.0,
        "bib@hogeschool-leiedal.example.be",
        "Onderwerp: Boete\n\nU heeft een boete van EUR 3,50 voor een te laat boek."
        f" Betalen vóór {_nl(d(-43))}.",
        key="b_library",
        x=_x("bill", "invited", "Pay the library fine", _nl(d(-43))),
    )
    fate(49, 12.0, "accept", "b_library")
    fate(46, 12.0, "done", "b_library")
    mail(
        2,
        8.0,
        "facturen@snelnet.example.be",
        f"Onderwerp: Factuur internet\n\nUw internetfactuur (EUR 32) vervalt op {_nl(d(12))}.",
        key="b_internet",
        x=_x("bill", "invited", "Pay the SnelNet internet bill", _nl(d(12))),
    )

    # ---- deadlines ----
    wa(
        6,
        16.0,
        CLASS,
        elif_,
        f"Reminder: ML report on decision trees is due {_en(d(0))} at 23:59!",
        key="d_ml",
        x=_x("deadline", "invited", "Hand in the ML decision-tree report", _en(d(0))),
    )
    wa(
        6,
        16.3,
        CLASS,
        ME,
        f"Thanks! I'll hand in my ML report on {_en(d(0))}.",
        key="d_ml",
        x=_x("deadline", "confirmed", "Hand in the ML decision-tree report", _en(d(0))),
    )
    fate(3, 20.0, "step", "d_ml", "Finish the pruning experiment")
    fate(3, 20.1, "step", "d_ml", "Write the conclusion and references")
    fate(1, 22.0, "step_done", "d_ml", 1)
    mail(
        48,
        14.0,
        "dr.martens@hogeschool-leiedal.example.be",
        f"Subject: Databases milestone 2\n\nMilestone 2 (the ER model) is due on {_en(d(-34))}.",
        key="d_db",
        x=_x("deadline", "invited", "Databases milestone 2", _en(d(-34))),
    )
    fate(47, 9.0, "accept", "d_db")
    fate(35, 23.0, "done", "d_db")
    wa(
        33,
        17.0,
        CLASS,
        ME,
        f"I still need to write the GenAI essay, it's due {_en(d(10))}.",
        key="d_essay",
        x=_x("deadline", "confirmed", "Write the Generative AI essay", _en(d(10))),
    )
    mail(
        19,
        9.0,
        "stages@cloudhaven.example.com",
        "Subject: Internship application\n\nThanks for your interest."
        f" Send your CV and letter by {_en(d(-8))}.",
        key="d_intern",
        x=_x("deadline", "invited", "Apply for the Cloudhaven internship", _en(d(-8))),
    )
    fate(18, 20.0, "accept", "d_intern")
    fate(9, 15.0, "wait", "d_intern", 5)
    mail(
        16,
        10.0,
        "bolsas@fundacao-aurora.example.pt",
        "Assunto: Bolsa de mérito\n\n"
        f"O formulário da bolsa de mérito tem de ser entregue até {_pt(d(6))}.",
        key="d_grant",
        x=_x("deadline", "invited", "Submit the Aurora scholarship form", _pt(d(6))),
    )
    fate(15, 21.0, "accept", "d_grant")
    fate(2, 21.0, "step", "d_grant", "Get the grade transcript from the student office")
    fate(0, 9.4, "prepare", "d_ml")
    wa(
        23,
        15.0,
        CLASS,
        ME,
        f"Statistics homework 4 is due {_en(d(5))}, I'll start once the dataset is up.",
        key="d_stats",
        x=_x("deadline", "confirmed", "Statistics homework 4", _en(d(5))),
    )
    fate(10, 18.0, "block", "d_stats", "waiting for the course page to publish the dataset")
    wa(
        40,
        12.0,
        CLASS,
        ME,
        f"I have to sign my Erasmus learning agreement before {_en(d(-15))}.",
        key="d_erasmus",
        x=_x("deadline", "confirmed", "Sign the Erasmus learning agreement", _en(d(-15))),
    )
    wa(
        27,
        18.0,
        CLASS,
        ME,
        f"Not doing Erasmus after all, cancel the learning agreement for {_en(d(-15))}.",
        key="d_erasmus",
        x=_x("deadline", "cancelled", "Sign the Erasmus learning agreement", _en(d(-15))),
    )
    wa(
        52,
        11.0,
        CLASS,
        elif_,
        f"Quiz on chapter 3 on {_en(d(-49))}, don't forget!",
        key="d_quiz",
        x=_x("deadline", "invited", "Chapter 3 quiz", _en(d(-49))),
    )
    wa(
        52,
        11.2,
        CLASS,
        ME,
        f"Got it, quiz on {_en(d(-49))}.",
        key="d_quiz",
        x=_x("deadline", "confirmed", "Chapter 3 quiz", _en(d(-49))),
    )
    fate(49, 13.0, "done", "d_quiz")
    wa(
        13,
        10.0,
        CLASS,
        ME,
        f"Portfolio upload for Project Studio is due {_en(d(8))}.",
        key="d_portfolio",
        x=_x("deadline", "confirmed", "Upload the Project Studio portfolio", _en(d(8))),
    )
    fate(4, 12.0, "retract", "d_portfolio")

    # ---- meetings ----
    mail(
        22,
        13.0,
        "k.declercq@hogeschool-leiedal.example.be",
        f"Subject: Project check-in\n\nCan we meet on {_en(d(-15))} at 14:00 to go over your plan?",
        key="m_super",
        x=_x("meeting", "invited", "Project check-in with the supervisor", _en(d(-15))),
    )
    fate(21, 9.0, "accept", "m_super")
    fate(17, 10.0, "move", "m_super", ("cal_supervisor", -14, 10.0, None))
    wa(
        8,
        12.0,
        FAMILY,
        ME,
        f"Marquei o dentista para {_pt(d(4))} às 15h.",
        key="m_dentist",
        x=_x("meeting", "confirmed", "Dentist appointment", _pt(d(4))),
    )
    fate(5, 9.0, "deny", "m_dentist", ("cal_dentist", 5, 15.0))
    wa(
        11,
        19.0,
        CLASS,
        ME,
        f"Project group meets on {_en(d(1))} at 17:00 in the library.",
        key="m_group",
        x=_x("meeting", "confirmed", "Project group meeting", _en(d(1))),
    )
    fate(7, 11.0, "move", "m_group", ("cal_group", 2, 17.0, "refuse"))
    mail(
        10,
        15.0,
        "verhuur@leiezicht-wonen.example.be",
        f"Onderwerp: Inspectie\n\nWe komen op {_nl(d(5))} om 10:00 de rookmelders nakijken.",
        key="m_landlord",
        x=_x("meeting", "invited", "Landlord smoke-alarm inspection", _nl(d(5))),
    )
    fate(9, 19.0, "accept", "m_landlord")
    fate(6, 19.0, "move", "m_landlord", ("cal_landlord", 5, 14.0, "timeout"))
    wa(
        36,
        20.0,
        CLASS,
        ME,
        f"Study session with Elif on {_en(d(-34))} for the databases exam.",
        key="m_study",
        x=_x("meeting", "confirmed", "Study session with Elif", _en(d(-34))),
    )
    fate(34, 18.0, "done", "m_study")
    mail(
        42,
        9.0,
        "careers@hogeschool-leiedal.example.be",
        f"Subject: Career fair\n\nThe career fair is on {_en(d(-28))}. Register your slot.",
        key="m_career",
        x=_x("meeting", "invited", "Career fair slot", _en(d(-28))),
    )
    fate(41, 20.0, "accept", "m_career")
    fate(31, 20.0, "dismiss", "m_career")
    wa(
        4,
        12.0,
        FAMILY,
        mum,
        f"Marquei-te o cabeleireiro para {_pt(d(16))}, pode ser?",
        key="m_hair",
        x=_x("meeting", "invited", "Haircut at Salão Brisa", _pt(d(16))),
    )
    wa(
        18,
        18.0,
        FRIENDS,
        ME,
        f"Coffee with my mentor Sofie on {_en(d(3))} at 10:00.",
        key="m_mentor",
        x=_x("meeting", "confirmed", "Coffee with mentor Sofie", _en(d(3))),
    )
    fate(2, 18.0, "retract", "m_mentor")
    wa(
        35,
        20.0,
        FRIENDS,
        ME,
        f"Band rehearsal on {_en(d(-24))} at 19:00 at Pieter's.",
        key="m_band",
        x=_x("meeting", "confirmed", "Band rehearsal", _en(d(-24))),
    )
    wa(
        28,
        20.0,
        FRIENDS,
        ME,
        f"Rehearsal on {_en(d(-24))} is cancelled, Pieter is ill.",
        key="m_band",
        x=_x("meeting", "cancelled", "Band rehearsal", _en(d(-24))),
    )

    # ---- other ----
    wa(
        44,
        9.0,
        FLAT,
        "wa_fietsherstel",
        f"Uw fiets is klaar. Ophalen kan tot {_nl(d(-40))}.",
        key="o_bike",
        x=_x("other", "invited", "Pick up the bike at Gentse Fietsherstel", _nl(d(-40))),
    )
    wa(
        44,
        9.3,
        FLAT,
        ME,
        f"Top, ik haal de fiets op {_nl(d(-40))} op.",
        key="o_bike",
        x=_x("other", "confirmed", "Pick up the bike at Gentse Fietsherstel", _nl(d(-40))),
    )
    fate(40, 17.0, "done", "o_bike")
    mail(
        1,
        14.0,
        "noreply@pakketpunt.example.be",
        f"Onderwerp: Uw pakket\n\nUw pakket ligt klaar in pakketpunt Kouter tot {_nl(d(0))}.",
        key="o_parcel",
        x=_x("other", "invited", "Collect the parcel at Kouter pickup point", _nl(d(0))),
    )
    fate(1, 18.0, "accept", "o_parcel")
    wa(
        5,
        22.0,
        FLAT,
        ME,
        f"I need to buy a birthday gift for Jonas before {_en(d(2))}.",
        key="o_gift",
        x=_x("other", "confirmed", "Buy a birthday gift for Jonas", _en(d(2))),
    )
    fate(4, 9.0, "step", "o_gift", "Ask Elif what he wanted")
    fate(4, 9.1, "step", "o_gift", "Order the book or the plant")
    fate(2, 10.0, "step_done", "o_gift", 1)
    wa(
        15,
        21.0,
        FAMILY,
        ME,
        "Tenho de renovar o passaporte no consulado antes do verão.",
        key="o_passport",
        x=_x("other", "confirmed", "Renew the passport at the consulate", "antes do verão"),
    )
    wa(
        37,
        10.0,
        FLAT,
        "wa_neighbour_an",
        f"Kan jij mijn planten water geven tot {_nl(d(-30))}?",
        key="o_plants",
        x=_x("other", "invited", "Water An's plants", _nl(d(-30))),
    )
    wa(
        37,
        10.5,
        FLAT,
        ME,
        f"Natuurlijk, ik geef ze water tot {_nl(d(-30))}.",
        key="o_plants",
        x=_x("other", "confirmed", "Water An's plants", _nl(d(-30))),
    )
    fate(30, 9.0, "done", "o_plants")
    wa(
        20,
        19.0,
        FAMILY,
        avo,
        f"Manda-me as fotografias da viagem até {_pt(d(-17))}, querida!",
        key="o_photos",
        x=_x("other", "invited", "Send the trip photos to avó", _pt(d(-17))),
        digest=({"kind": "person", "text": "Avó Lurdes", "relation": "family", "messages": [1]},),
    )
    wa(
        20,
        19.4,
        FAMILY,
        ME,
        f"Mando-te as fotos até {_pt(d(-17))}, avó!",
        key="o_photos",
        x=_x("other", "confirmed", "Send the trip photos to avó", _pt(d(-17))),
    )
    fate(17, 20.0, "done", "o_photos")
    wa(
        60,
        20.0,
        OLD_FLAT,
        "wa_old_flatmate",
        f"Kun je mijn boek terugbrengen vóór {_nl(d(-50))}?",
        key="o_book",
        x=_x("other", "invited", "Return Pieter's book", _nl(d(-50))),
    )
    wa(
        60,
        20.3,
        OLD_FLAT,
        ME,
        f"Ja, ik breng het boek terug op {_nl(d(-50))}.",
        key="o_book",
        x=_x("other", "confirmed", "Return the old flatmate's book", _nl(d(-50))),
    )
    fate(50, 20.0, "dismiss", "o_book")
    mail(
        6,
        9.0,
        "vrijwilligers@voedselbank-gent.example.org",
        f"Subject: Volunteer shift\n\nCould you help at the food bank on {_en(d(13))}?",
        key="o_volunteer",
        x=_x("other", "invited", "Volunteer shift at the food bank", _en(d(13))),
    )

    # ---- noise: read, nothing to do ----
    wa(
        63,
        21.0,
        FRIENDS,
        jonas,
        "Did you see the match last night? Unreal ending.",
        digest=({"kind": "person", "text": "Jonas", "relation": "friend", "messages": [1]},),
    )
    wa(58, 13.0, FAMILY, mum, "O gato dormiu o dia todo outra vez 😄")
    wa(53, 8.0, FLAT, jonas, "Wie heeft de oplader van de stofzuiger gezien?")
    wa(
        43,
        22.0,
        CLASS,
        elif_,
        "haha this lecture was so long",
        digest=({"kind": "person", "text": "Elif", "relation": "colleague", "messages": [1]},),
    )
    wa(32, 9.0, FRIENDS, pieter, "Goedemorgen allemaal ☀️")
    wa(24, 20.0, FAMILY, avo, "Beijinhos da avó, tenho saudades tuas.")
    wa(
        16,
        13.0,
        FLAT,
        jonas,
        "Pizza tonight? I'm cooking.",
        digest=(
            {"kind": "preference", "text": "Jonas likes cooking for the flat", "messages": [1]},
        ),
    )
    wa(7, 23.0, CLASS, elif_, "Anyone has the slides of week 9?")
    wa(1, 19.0, FRIENDS, jonas, "Sending the photos from Lisbon in a minute")
    mail(
        57,
        6.0,
        "news@stadsbib-gent.example.be",
        "Onderwerp: Nieuwsbrief\n\nNieuwe boeken deze maand.",
    )
    mail(
        39,
        6.0,
        "deals@brisa-air.example.com",
        "Subject: Winter sale\n\nFlights from EUR 29 this week only.",
    )
    mail(
        26,
        6.0,
        "noreply@campus-app.example.org",
        "Subject: Weekly digest\n\nThree new posts in your groups.",
    )
    mail(
        11,
        6.0,
        "promo@ritmo-telecom.example.com",
        "Subject: More data\n\nUpgrade to 20 GB for EUR 2 more.",
    )
    mail(
        3,
        6.0,
        "news@hogeschool-leiedal.example.be",
        "Subject: Campus news\n\nThe library opens late this week.",
    )
    for n, m in enumerate(msgs):
        msgs[n] = Msg(**{**m.__dict__, "pid": f"{m.src}_{n:03d}"})
    return msgs, fates


def _tail(text: str) -> str:
    """The last line of a message: what a prompt shows verbatim (it escapes line breaks)."""
    return text.splitlines()[-1]


def scripted_model(msgs: list[Msg], model_name: str) -> FunctionModel:
    """Triage and digest answers by what the prompt's NEW messages say (synthetic texts only)."""
    triage = {_tail(m.text): m.x for m in msgs if m.x is not None}
    digests = {_tail(m.text): m.digest for m in msgs if m.digest}

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        prompt = next(
            p.content
            for m in reversed(messages)
            for p in m.parts
            if isinstance(p, UserPromptPart) and isinstance(p.content, str)
        )
        new = prompt.split("NEW messages:")[-1]
        if _DIGEST_MARK in repr(messages):
            items = next((list(v) for k, v in digests.items() if k in new), [])
            text = json.dumps({"items": items})
        else:
            hit = next((v for k, v in triage.items() if k in new), _NONE)
            text = hit.model_dump_json()
        return ModelResponse(
            parts=[TextPart(text)], usage=RequestUsage(input_tokens=640, output_tokens=72)
        )

    return FunctionModel(
        answer,
        model_name=model_name,
        profile={"supports_json_schema_output": True, "supports_thinking": True},
    )


def local_slot(now: datetime, day: int, hour: float) -> datetime:
    """The instant of `hour` (Brussels) on the day `day` days after `now`'s local date."""
    local = datetime.combine(
        now.astimezone(ZONE).date() + timedelta(days=day),
        time(int(hour), round(hour % 1 * 60)),
        tzinfo=ZONE,
    )
    return local.astimezone(UTC)


def propose_move(
    store: Store,
    calendar: FakeCalendar,
    task: Any,
    event_id: str,
    start: datetime,
    *,
    tag: str,
    now: datetime,
) -> ProposedAction:
    """John's background proposal to move a calendar event by an hour-long slot (an exact
    approval: action ID, payload hash and nonce)."""
    spec = spec_for(CapabilityId.CALENDAR_MOVE_EVENT)
    stored = calendar.readback(event_id)
    payload = ActionPayload(
        owner_id=OWNER,
        capability=CapabilityId.CALENDAR_MOVE_EVENT,
        capability_version=spec.capability_version,
        payload_schema_version=spec.payload_schema_version,
        target=CALENDAR_ID,
        arguments={
            "calendar_id": CALENDAR_ID,
            "event_id": event_id,
            "etag": stored.etag if stored is not None else "1",
            "title": task.title,
            "start": to_text(start),
            "end": to_text(start + timedelta(hours=1)),
        },
        obligation_id=task.obligation_id,
        obligation_revision=task.revision,
        policy_revision=POLICY_REVISION,
    )
    return ActionService(store).propose(
        fixture_ctx(),
        payload,
        intent_key=f"seed-move:{event_id}:{tag}",
        now=now,
        target_connection_id=CAL,
    )


# --- the timeline --------------------------------------------------------------------------------


class SeedClock(VirtualClock):
    """Virtual wall time; each model call spends a fixed, deterministic slice of active time."""

    def __init__(self, start: datetime) -> None:
        super().__init__(start)
        self._spent = 0.0

    def monotonic(self) -> float:
        self._spent += 0.45
        return self._spent


class Feed:
    """A provider that hands over what was queued, as one page per run (the real `SyncRunner`
    stages and publishes it)."""

    def __init__(self, provider: str, fail: list[ErrorCategory] | None = None) -> None:
        self.provider = provider
        self.queue: list[StagedEvent] = []
        self.fail = fail if fail is not None else []
        self._token = 0

    def query_fingerprint(self) -> str:
        return payload_hash({"seed_feed": self.provider})

    async def fetch_page(self, batch: SyncBatch, token: str | None, page: str | None) -> Any:
        if self.fail:
            raise PaError(self.fail.pop(0), "synthetic provider failure")
        items, self.queue = tuple(self.queue[:100]), self.queue[100:]
        self._token += 1
        if self.queue:
            return ProviderPage(items=items, next_page=f"p{self._token}")
        return ProviderPage(items=items, final_token=f"t{self._token}")


@dataclass
class World:
    """The seeded store and the fakes that hold the provider side of it."""

    work: Path
    store: Store
    clock: VirtualClock
    calendar: FakeCalendar
    channel: FakeOwnerChannel
    tasks: dict[str, ObligationId] = field(default_factory=dict)
    pending: list[str] = field(default_factory=list)  # pending approval action IDs
    held: list[str] = field(default_factory=list)  # held calendar confirmations


_CLASSES = (  # weekday, start hour, hours, title, room (classes, and the weekend habits)
    (0, 8.5, 2, "Machine Learning — lecture", "B.204"),
    (1, 13.0, 3, "Databases — lab", "Lab 3"),
    (2, 10.0, 2, "Generative AI — seminar", "C.012"),
    (3, 14.0, 2, "Statistics — tutorial", "B.110"),
    (4, 9.0, 3, "Project Studio", "Studio 1"),
    (5, 11.0, 2, "Climbing with Jonas", "Blok Oost"),
    (6, 18.5, 1, "Video call with mãe and avó", ""),
)
_ONE_OFFS = (  # id, day offset, hour, hours, title
    ("cal_supervisor", -15, 14.0, 1, "Project check-in with K. Declercq"),
    ("cal_group", 1, 17.0, 1, "Project group meeting (library)"),
    ("cal_mentor", 3, 10.0, 1, "Coffee with Sofie"),
    ("cal_dentist", 4, 15.0, 1, "Dentist — Dr. Verhulst"),
    ("cal_landlord", 5, 10.0, 1, "Smoke-alarm inspection (landlord)"),
    ("cal_xmas", 19, 7.0, 3, "Fly to Porto?"),
)


class Seeder:
    def __init__(self, work: Path, now: datetime) -> None:
        self.work = work
        self.now = now
        self.start = now - timedelta(days=HISTORY_DAYS)
        work.mkdir(parents=True, exist_ok=True)
        if is_seeded(work) or (work / "pa.db").exists():
            raise PaError(ErrorCategory.INVALID_INPUT, "the seed needs an empty folder")
        self.clock = SeedClock(self.start)
        self.store = open_store(work / "pa.db")
        self.fixture = fixture_ctx()
        self.owner = owner_ctx()
        self.chat = owner_ctx(TrustedChannel.OWNER_CHAT)
        self.msgs, self.fates = script(now)
        self.model = scripted_model(self.msgs, settings_for(work).agent_model)
        self.feeds = {
            WA: Feed("whatsapp"),
            MAIL: Feed("gmail"),
            CAL: Feed("google_calendar"),
        }
        self.runner = SyncRunner(self.store.sync, self.store.jobs, rng=random.Random(7))  # noqa: S311 - seeded jitter
        self.windows = WindowRepository(self.store.db)
        self.limits = WindowLimits()
        self.obligations = ObligationService(self.store)
        self.actions = ActionService(self.store)
        self.approvals = ApprovalService(self.store)
        self.calendar = FakeCalendar(self.clock, str(CAL))
        self.channel = FakeOwnerChannel(
            str(CONTROL), CONTROL_CHAT, self.clock, owner_handle=CONTROL_HANDLE
        )
        self.log = ConversationLog(self.store, self.clock)
        self.notes = OwnerNotes(self.store, self.clock)
        self.tasks: dict[str, ObligationId] = {}
        self.events: dict[str, Msg] = {}  # message pid -> message (to retract it)
        self.created_by: dict[str, Msg] = {}  # task key -> its first message
        self.owner_entity: Any = None
        self.turns = 0
        self.runs = 0

    # --- plumbing --------------------------------------------------------------------------

    def _register(self) -> None:
        for cid, provider, principal in (
            (WA, "whatsapp", ME),
            (MAIL, "gmail", ME_MAIL),
            (CAL, "google_calendar", "cal_principal_seed"),
            (CONTROL, "telegram", "tg_seed_bot"),
        ):
            self.store.connections.register_connection(
                self.fixture,
                Connection(
                    connection_id=cid,
                    owner_id=OWNER,
                    provider=provider,
                    provider_principal=principal,
                    state=ConnectionState.ACTIVE,
                    generation=1,
                ),
                self.clock.now(),
            )

    def _event(self, m: Msg, *, delete: bool = False) -> StagedEvent:
        conn = WA if m.src == "wa" else MAIL
        principal = ME if m.src == "wa" else ME_MAIL
        body = "" if delete else m.text
        kind = (
            EventKind.DELETE
            if delete
            else (EventKind.MESSAGE if m.src == "wa" else EventKind.EMAIL)
        )
        revision = "2" if delete else "1"
        stamp = self.clock.now()
        return StagedEvent(
            event=SourceEvent(
                event_id=EventId(f"evt_seed_{m.pid}_{revision}"),
                owner_id=OWNER,
                connection_id=conn,
                connection_generation=1,
                provider_id=m.pid,
                revision=revision,
                revision_authority=RevisionAuthority.PROVIDER_ORDERED,
                event_kind=kind,
                provider_principal=principal,
                resource_id=m.chat,
                author_handle=m.sender,
                source_created_at=m.at,
                anchor=TemporalAnchor(
                    precision=TemporalPrecision.INSTANT,
                    provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
                    at=stamp,
                    zone="Europe/Brussels",
                ),
                observed_at=stamp,
                content_hash=content_hash(body),
            ),
            body=body,
        )

    async def _sync(self, conn: ConnectionId) -> None:
        while True:
            receipt = await self.runner.run_once(
                self.fixture, self.feeds[conn], conn, self.clock.now()
            )
            if receipt is not None and not self.feeds[conn].queue:
                return

    async def _process(self) -> None:
        """What one worker pass does after a sync: windows, triage, digest."""
        self.windows.process_event_jobs(
            self.fixture,
            self.store.jobs,
            WORKER,
            self.clock.now(),
            timedelta(minutes=1),
            self.limits,
        )
        self.clock.advance(timedelta(milliseconds=self.limits.max_age_ms + 1_000))
        self.windows.close_due_windows(self.fixture, self.clock.now(), self.limits)
        await process_triage_jobs(
            self.fixture,
            self.store,
            self.model,
            FactPublishingLinker(self.store, self.clock, ME),
            {ME},
            self.clock,
            WORKER,
            timedelta(minutes=3),
        )
        while (
            await digest_next_window(
                self.fixture, self.store, self.model, self.clock, {ME}, {"whatsapp"}
            )
        ).value not in {"none", "unavailable"}:
            pass

    def _open_ids(self) -> set[ObligationId]:
        return {o.obligation_id for o in self.obligations.list_obligations(self.fixture)}

    async def ingest(self, m: Msg) -> None:
        before = self._open_ids()
        conn = WA if m.src == "wa" else MAIL
        self.feeds[conn].queue.append(self._event(m))
        await self._sync(conn)
        self.events[m.pid] = m
        if self.owner_entity is None and m.sender == ME:
            self.owner_entity = seed_fixture_owner(self.store, self.clock, self.fixture, WA, ME)
        await self._process()
        new = self._open_ids() - before
        if m.key is not None and new and m.key not in self.tasks:
            self.tasks[m.key] = sorted(new)[0]
            self.created_by[m.key] = m

    async def calendar_sync(self) -> None:
        today = self.now.astimezone(ZONE).date()
        events: list[tuple[str, date, float, float, str, str]] = []
        first = today - timedelta(days=HISTORY_DAYS)
        for offset in range(HISTORY_DAYS + 15):
            day = first + timedelta(days=offset)
            for weekday, hour, hours, title, room in _CLASSES:
                if day.weekday() == weekday:
                    events.append((f"cls_{day:%Y%m%d}_{weekday}", day, hour, hours, title, room))
        for eid, offset, hour, hours, title in _ONE_OFFS:
            events.append((eid, today + timedelta(days=offset), hour, hours, title, ""))
        stamp = self.clock.now()
        for eid, day, hour, hours, title, room in events:
            start = datetime.combine(day, time(int(hour), round(hour % 1 * 60)), tzinfo=ZONE)
            end = start + timedelta(hours=hours)
            body = render_body(
                CalendarEvent(
                    id=eid,
                    etag="1",
                    summary=title,
                    description=f"Room {room}" if room else "",
                    start=timed(start.isoformat(), "Europe/Brussels"),
                    end=timed(end.isoformat(), "Europe/Brussels"),
                    organizer=CalendarPerson(self=True),
                )
            )
            self.feeds[CAL].queue.append(
                StagedEvent(
                    event=SourceEvent(
                        event_id=EventId(f"evt_seed_cal_{eid}"),
                        owner_id=OWNER,
                        connection_id=CAL,
                        connection_generation=1,
                        provider_id=eid,
                        revision="1",
                        revision_authority=RevisionAuthority.PROVIDER_ORDERED,
                        event_kind=EventKind.CALENDAR_CHANGE,
                        provider_principal="cal_principal_seed",
                        resource_id=CALENDAR_ID,
                        occurrence_key=f"{CALENDAR_ID}|{eid}|",
                        source_revision_at=stamp,
                        anchor=TemporalAnchor(
                            precision=TemporalPrecision.INSTANT,
                            provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
                            at=stamp,
                        ),
                        observed_at=stamp,
                        content_hash=content_hash(body),
                    ),
                    body=body,
                )
            )
            self.calendar.add_event(eid, start.astimezone(UTC), end.astimezone(UTC), etag="1")
        await self._sync(CAL)

    # --- task changes ----------------------------------------------------------------------

    def _task(self, key: str) -> Any:
        found = self.obligations.get_obligation(self.fixture, self.tasks[key])
        assert found is not None, key
        return found

    def propose_move(self, key: str, event_id: str, day: int, hour: float, tag: str) -> Any:
        start = local_slot(self.now, day, hour)
        task = self._task(key)
        return propose_move(
            self.store, self.calendar, task, event_id, start, tag=tag, now=self.clock.now()
        )

    def decide(self, proposed: ProposedAction, kind: ApprovalDecisionKind, tag: str) -> None:
        self.approvals.record(
            self.owner,
            ApprovalDecision(
                owner_id=OWNER,
                channel=TrustedChannel.OWNER_CHAT,
                provider_message_id=f"seed_decision_{tag}",
                action_id=proposed.proposal.action_id,
                decision=kind,
                payload_hash=proposed.proposal.payload_hash,
                nonce=proposed.nonce,
                received_at=self.clock.now(),
            ),
            self.clock.now(),
        )

    def _block(self, key: str, reason: str) -> None:
        """No service moves a task to `blocked`; this is the transition the model allows."""
        with self.store.writer.transaction() as conn:
            task = ObligationRepository.get(conn, OWNER, self.tasks[key])
            assert task is not None
            moved = task.transitioned(
                TransitionCommand(
                    obligation_id=task.obligation_id,
                    expected_revision=task.revision,
                    to_state=ObligationState.BLOCKED,
                    reason=reason,
                    requested_at=self.clock.now(),
                )
            )
            ObligationRepository.update(conn, moved, task.revision)
            ObligationRepository.insert_event(conn, moved, task.state, reason, None, ())

    async def apply(self, f: Fate) -> None:
        if f.key not in self.tasks:
            raise PaError(ErrorCategory.VERIFIER_FAILED, f"seed task {f.key} was not created")
        now = self.clock.now()
        oid = self.tasks[f.key]
        rev = self._task(f.key).revision
        o = self.obligations
        match f.op:
            case "accept" | "reject":
                o.decide_proposed(
                    self.owner, oid, accept=f.op == "accept", expected_revision=rev, now=now
                )
            case "done":
                o.complete_by_owner(
                    self.owner, oid, expected_revision=rev, receipt_key=f"seed:{f.key}", now=now
                )
            case "dismiss":
                o.dismiss_open_task(self.owner, oid, expected_revision=rev, now=now)
            case "wait":
                o.wait_external(
                    self.owner,
                    oid,
                    follow_up_at=now + timedelta(days=f.arg),
                    expected_revision=rev,
                    now=now,
                )
            case "block":
                self._block(f.key, f.arg)
            case "step":
                StepService(self.store).add(self.owner, oid, f.arg, now=now)
            case "step_done":
                StepService(self.store).mark(self.owner, oid, f.arg, StepState.DONE, now=now)
            case "retract":
                source = self.created_by[f.key]
                self.feeds[WA].queue.append(self._event(source, delete=True))
                await self._sync(WA)
                await self._process()
            case "prepare":  # the text itself is stored by `refresh` (any new event voids it)
                self.run("specialist", calls=2, seconds=6.4)
            case "move":
                event_id, day, hour, fault = f.arg
                proposed = self.propose_move(f.key, event_id, day, hour, "approved")
                self.decide(proposed, ApprovalDecisionKind.APPROVE, f.key)
                if fault == "refuse":
                    self.calendar.refuse_next()
                elif fault == "timeout":
                    self.calendar.timeout_next()
                dispatch_ready(self.store, self.calendar, self.clock)
            case "deny":
                event_id, day, hour = f.arg
                proposed = self.propose_move(f.key, event_id, day, hour, "denied")
                self.decide(proposed, ApprovalDecisionKind.DENY, f.key)
            case _:
                raise PaError(ErrorCategory.INVALID_INPUT, f"unknown seed op {f.op}")

    # --- owner chat, notes, facts, runs ----------------------------------------------------

    def turn(self, text: str, reply: str) -> Any:
        self.turns += 1
        turn = self.log.record_owner_message(
            self.chat,
            connection_id=str(CONTROL),
            chat_id=APP_CHAT_ID,
            provider_message_id=f"app_seed_{self.turns}",
            text=text,
            sent_at=self.clock.now(),
        )
        self.log.record_reply(self.chat, turn, reply)
        self.run("chat", calls=2, seconds=3.1)
        return turn

    def run(
        self,
        role: str,
        *,
        calls: int,
        seconds: float,
        failure: ErrorCategory | None = None,
    ) -> None:
        card = next(c for c in ROLE_CARDS.values() if c.role.value == role)
        now = self.clock.now()
        self.runs += 1  # one ID and one episode per run, even two in the same second
        key = f"seed-run:{self.runs}"
        budget = EpisodeRepository(self.store.db).get_or_create_keyed(self.fixture, key, now)
        used = budget.model_copy(
            update={"calls_used": calls, "active_ms_used": int(seconds * 1000)}
        )
        status = RunStatus.COMPLETED
        if failure is ErrorCategory.BUDGET_EXHAUSTED:
            status = RunStatus.BUDGET_EXHAUSTED
        elif failure is not None:
            status = RunStatus.FAILED
        RunRepository(self.store.db).record(
            self.fixture,
            RunOutcome(
                run_id=RunId(f"run_seed_{self.runs:03d}_{role}"),
                episode_id=EpisodeId(budget.episode_id),
                owner_id=OWNER,
                status=status,
                model_id=self.model.model_name,
                prompt_version=card.prompt_version,
                model_calls=calls,
                started_at=now,
                ended_at=now + timedelta(seconds=seconds),
                failure=None if failure is None else Failure(category=failure, message="synthetic"),
                input_tokens=900 * calls,
                output_tokens=110 * calls,
            ),
            used,
            None,
            None,
            worker_id=WORKER,
        )

    def owner_life(self) -> list[tuple[datetime, Callable[[], Awaitable[None] | None]]]:
        """Chat turns, notes, facts and background runs, placed on the timeline."""
        today = self.now.astimezone(ZONE).date()

        def at(ago: int, hour: float) -> datetime:
            local = datetime.combine(
                today - timedelta(days=ago), time(int(hour), round(hour % 1 * 60)), tzinfo=ZONE
            )
            return min(local.astimezone(UTC), self.now - timedelta(minutes=20))

        notes: dict[str, str] = {}

        def note(
            text: str, kind: NoteKind = NoteKind.NOTE, key: str | None = None, tag: str = ""
        ) -> Callable[[], None]:
            def go() -> None:
                turn = self.turn(f"Remember: {text}", "Saved to your notes.")
                change = self.notes.save(
                    self.chat,
                    kind=kind,
                    text=text,
                    source=NoteSource.OWNER_STATED,
                    turn_id=turn.turn_id,
                    key=key,
                )
                if tag:
                    notes[tag] = change.note.note_id

            return go

        def update(tag: str, text: str) -> Callable[[], None]:
            def go() -> None:
                turn = self.turn(f"Actually, {text}", "Updated your note.")
                self.notes.update(
                    self.chat,
                    notes[tag],
                    text=text,
                    turn_id=turn.turn_id,
                    source=NoteSource.OWNER_STATED,
                )

            return go

        def derived(text: str) -> Callable[[], None]:
            def go() -> None:
                turn = self.turn(text, "Got it.")
                self.notes.save(
                    self.chat,
                    kind=NoteKind.PROFILE,
                    text=text,
                    source=NoteSource.MODEL_FROM_MESSAGE,
                    turn_id=turn.turn_id,
                    derived_from=(f"event:{turn.event_id}",),
                )

            return go

        def ask(text: str, reply: str) -> Callable[[], None]:
            def go() -> None:
                self.turn(text, reply)

            return go

        facts: dict[str, Any] = {}

        def fact(
            tag: str, predicate: str, value: Any, msg_key: str, supersede: str | None = None
        ) -> Callable[[], None]:
            def go() -> None:
                source = next(
                    m
                    for m in self.msgs
                    if m.pid in self.events and m.key == msg_key and m.sender == ME
                )
                ref = EvidenceRef(
                    source_event_id=EventId(f"evt_seed_{source.pid}_1"),
                    provider_id=source.pid,
                    revision="1",
                    observed_at=self._observed(source.pid),
                    span_start=0,
                    span_end=len(source.text),
                )
                previous = facts.get(supersede) if supersede else None
                receipt = FactService(self.store, self.clock).apply(
                    self.fixture,
                    FactDelta(
                        mutation_key=f"seed-fact:{tag}",
                        subject_id=self.owner_entity,
                        predicate=predicate,
                        operation=FactOperation.ASSERT,
                        value=value,
                        effective=TimeWindow(start=self.clock.now(), uncertain=False),
                        observed_at=ref.observed_at,
                        evidence=(ref,),
                        authority=FactAuthority.OWNER if previous else FactAuthority.SOURCE,
                        supersedes=(previous.fact_id,) if previous else (),
                        expected_revision=previous.revision if previous else 0,
                    ),
                )
                facts[tag] = receipt

            return go

        life: list[tuple[datetime, Callable[[], Awaitable[None] | None]]] = [
            (at(62, 21.0), note("en", NoteKind.PROFILE, "language")),
            (
                at(61, 21.0),
                note("I fly from Brussels or Charleroi, never Amsterdam.", tag="airports"),
            ),
            (at(59, 20.0), note("Window seat on flights, please.", tag="seat")),
            (at(41, 20.0), update("seat", "Aisle seat on flights: I get up a lot.")),
            (
                at(57, 19.0),
                derived("My classes are on weekdays, so trips start on Friday evening."),
            ),
            (
                at(54, 20.0),
                ask(
                    "What is due this week?",
                    "The databases milestone on Friday and the chapter 3 quiz.",
                ),
            ),
            (at(45, 22.0), note("Budget for flights home: at most EUR 150 return.", tag="budget")),
            (at(19, 22.0), update("budget", "Budget for flights home: at most EUR 120 return.")),
            (
                at(38, 18.0),
                ask(
                    "Did I pay the phone bill?", "Not yet: Ritmo Telecom, EUR 24.99, due in a week."
                ),
            ),
            (at(29, 21.0), derived("Jonas is my flatmate; his birthday is in December.")),
            (
                at(14, 9.0),
                ask("Wat staat er morgen op mijn agenda?", "Databases lab from 13:00 to 16:00."),
            ),
            (at(8, 21.0), note("Dentist is Dr. Verhulst, Kouterstraat 12 (invented).")),
            (
                at(4, 21.0),
                ask(
                    "Quanto custa um voo para o Porto no dia 19?",
                    "Between EUR 64 and EUR 89 direct.",
                ),
            ),
            (
                at(1, 20.0),
                ask(
                    "Remind me what is left for Christmas.",
                    "Book the flight; the steps are on the task.",
                ),
            ),
            (at(56, 20.5), fact("city", "location", "Ghent", "t_xmas")),
            (
                at(18, 20.5),
                fact("city2", "location", "Ghent, Leiezicht flat", "t_xmas", supersede="city"),
            ),
            (
                at(44, 20.5),
                fact(
                    "price",
                    "preference.travel.max_price",
                    Money(amount_minor=15000, currency="EUR"),
                    "t_xmas",
                ),
            ),
            (
                at(19, 22.5),
                fact(
                    "price2",
                    "preference.travel.max_price",
                    Money(amount_minor=12000, currency="EUR"),
                    "t_xmas",
                    supersede="price",
                ),
            ),
        ]
        for ago in range(HISTORY_DAYS - 2, 0, -3):
            life.append((at(ago, 8.0), lambda: self.run("briefer", calls=1, seconds=2.2)))
        for ago, role, calls, secs, failure in (
            (50, "planner", 3, 11.0, None),
            (33, "planner", 4, 14.5, None),
            (27, "owner_facts", 1, 1.8, None),
            (21, "specialist", 8, 118.0, ErrorCategory.BUDGET_EXHAUSTED),
            (12, "owner_facts", 1, 1.6, None),
            (5, "specialist", 1, 0.4, ErrorCategory.SOURCE_UNAVAILABLE),
            (0, "voice", 1, 0.9, None),
        ):
            life.append(
                (
                    at(ago, 15.0),
                    (
                        lambda r=role, c=calls, s=secs, fl=failure: self.run(
                            r, calls=c, seconds=s, failure=fl
                        )
                    ),
                )
            )
        return life

    def _observed(self, pid: str) -> datetime:
        with self.store.db.reader() as conn:
            row = conn.execute(
                "SELECT observed_at FROM source_events WHERE owner_id=? AND provider_id=?"
                " AND revision='1'",
                (OWNER, pid),
            ).fetchone()
        return from_text(row["observed_at"])

    async def forget_chat(self) -> None:
        erase_chat_checked(self.store, self.owner, ChatRef(WA, OLD_FLAT), clock=self.clock.now)

    async def failing_and_paused(self) -> None:
        """The calendar fails twice at the end (rate limited, then unreachable); the owner pauses
        Gmail. (A paused source's messages cannot back a new preparation, so WhatsApp, which
        backs them, stays on.)"""
        self.feeds[CAL].fail = [ErrorCategory.RATE_LIMITED, ErrorCategory.SOURCE_UNAVAILABLE]
        for _ in range(2):
            with contextlib.suppress(PaError):  # the failure is what this step records
                await self.runner.run_once(self.fixture, self.feeds[CAL], CAL, self.clock.now())
            self.clock.advance(timedelta(minutes=20))
        self.store.connections.set_connection_state(
            self.owner,
            MAIL,
            ConnectionState.PAUSED,
            self.clock.now(),
            expected=ConnectionState.ACTIVE,
        )

    def save_tasks(self) -> None:
        (self.work / TASKS_FILE).write_text(json.dumps(self.tasks, indent=1), encoding="utf-8")

    def remind(self) -> None:
        deliver_due_reminders(self.owner, self.store, self.channel, self.clock, WORKER)

    def daily(self, day: int) -> Callable[[], Awaitable[None]]:
        """The worker's daily pass: due reminders, and a weekly empty calendar sync."""

        async def go() -> None:
            self.remind()
            if day % 7 == 0:
                await heartbeat(self.store, self.clock, CAL)

        return go

    async def build(self) -> World:
        self._register()
        timeline: list[tuple[datetime, int, Callable[[], Awaitable[None] | None]]] = []
        timeline.append((self.start + timedelta(hours=1), 0, self.calendar_sync))
        for day in range(1, HISTORY_DAYS):
            timeline.append((self.start + timedelta(days=day), 0, self.daily(day)))
        for m in self.msgs:
            timeline.append((m.at, 1, lambda m=m: self.ingest(m)))
        for f in self.fates:
            timeline.append((f.at, 2, lambda f=f: self.apply(f)))
        for at, go in self.owner_life():
            timeline.append((at, 3, go))
        timeline.append((self.now - timedelta(days=20), 4, self.forget_chat))
        timeline.append((self.now - timedelta(hours=2), 5, self.failing_and_paused))
        timeline.sort(key=lambda t: (t[0], t[1]))
        for at, _, go in timeline:
            if at > self.clock.now():
                self.clock.set_wall(at)
            result = go()
            if result is not None:
                await result
        if self.now > self.clock.now():
            self.clock.set_wall(self.now)
        self.remind()
        await heartbeat(self.store, self.clock, WA)
        world = World(self.work, self.store, self.clock, self.calendar, self.channel, self.tasks)
        refresh(world)
        return world


PREPARED = {
    "t_xmas": "Three direct options to Porto on 19/12: 07:05 (EUR 64), 12:40 (EUR 89),"
    " 18:15 (EUR 71). Nothing is booked; the booking stays with you.",
    "d_ml": "Still open in the report: the pruning results table and the conclusion."
    " The hand-in page is the course site; nothing is submitted for you.",
}


def refresh(world: World) -> None:
    """Fresh pending approvals and held calendar confirmations at the world's `now`: a calendar
    approval lives ten minutes (policy), so a restarted server proposes new ones."""
    store, clock = world.store, world.clock
    now = clock.now()
    fixture = fixture_ctx()
    service = ObligationService(store)
    actions = ActionService(store)
    stamp = int(now.timestamp())
    for key, event_id, day, hour in (
        ("m_dentist", "cal_dentist", 4, 16.0),
        ("m_group", "cal_group", 2, 18.0),
    ):
        task = service.get_obligation(fixture, world.tasks[key])
        if task is None or task.state.value not in {"active", "waiting_user"}:
            continue
        start = local_slot(now, day, hour)
        if world.calendar.readback(event_id) is None:
            world.calendar.add_event(event_id, start - timedelta(hours=1), start, etag="1")
        proposed = propose_move(
            store, world.calendar, task, event_id, start, tag=str(stamp), now=now
        )
        world.pending.append(str(proposed.proposal.action_id))
    log = ConversationLog(store, clock)
    chat = owner_ctx(TrustedChannel.OWNER_CHAT)
    for n, (title, day, hour) in enumerate(
        (("Study block: ML report", 0, 20.0), ("Call with Teresa about Christmas", 1, 19.0))
    ):
        turn = log.record_owner_message(
            chat,
            connection_id=str(CONTROL),
            chat_id=APP_CHAT_ID,
            provider_message_id=f"app_seed_hold_{stamp}_{n}",
            text=f"Put '{title}' in my calendar.",
            sent_at=now,
        )
        start = local_slot(now, day, hour)
        payload = calendar_create_payload(
            OWNER,
            calendar_id=CALENDAR_ID,
            intent_key=f"seed-hold:{stamp}:{n}",
            title=title,
            start=start,
            end=start + timedelta(hours=1),
        )
        proposed = actions.propose(
            chat,
            payload,
            intent_key=f"seed-hold:{stamp}:{n}",
            now=now,
            origin=ProposalOrigin.OWNER_CHAT,
            turn_id=turn.turn_id,
            tainted=True,
            target_connection_id=CAL,
        )
        world.held.append(str(proposed.proposal.action_id))
    with store.db.reader() as conn:
        epoch = conn.execute("SELECT epoch FROM context_versions WHERE owner_id=?", (OWNER,))
        owner_epoch = epoch.fetchone()[0]
    # A preparation is voided by any later source event (the context changed), so it is made last.
    for key, text in PREPARED.items():
        task = service.get_obligation(fixture, world.tasks[key])
        if task is None or task.state.value != "active":
            continue
        PreparationService(store, clock).prepare(
            fixture,
            PreparationRequest(
                request_key=f"seed-prep:{key}:{stamp}",
                owner_epoch=owner_epoch,
                obligation_id=task.obligation_id,
                expected_obligation_revision=task.revision,
                content=text,
                evidence=task.evidence[:1],
            ),
        )


async def heartbeat(store: Store, clock: VirtualClock, connection: ConnectionId) -> None:
    """An empty sync through the real runner, so the source reads as fresh."""
    provider = {CAL: "google_calendar", WA: "whatsapp", MAIL: "gmail"}[connection]
    await SyncRunner(store.sync, store.jobs).run_once(
        fixture_ctx(), Feed(provider), connection, clock.now()
    )


TASKS_FILE = "seed-tasks.json"


def is_seeded(work_dir: Path) -> bool:
    return (work_dir / TASKS_FILE).is_file()


async def seed(work_dir: Path, now: datetime) -> World:
    """Build the world in an empty `work_dir`; the store stays open in the returned `World`."""
    seeder = Seeder(work_dir, now.astimezone(UTC))
    world = await seeder.build()
    seeder.save_tasks()
    return world


def reopen(work_dir: Path, now: datetime) -> World:
    """Open a seeded folder again at `now`, with fresh fakes and fresh pending approvals."""
    clock = VirtualClock(now.astimezone(UTC))
    tasks = json.loads((work_dir / TASKS_FILE).read_text(encoding="utf-8"))
    world = World(
        work_dir,
        open_store(work_dir / "pa.db"),
        clock,
        FakeCalendar(clock, str(CAL)),
        FakeOwnerChannel(str(CONTROL), CONTROL_CHAT, clock, owner_handle=CONTROL_HANDLE),
        {k: ObligationId(v) for k, v in tasks.items()},
    )
    refresh(world)
    return world


# --- serving it ----------------------------------------------------------------------------------


@dataclass
class AppParts:
    """What `create_app` takes besides the sign-in state, wired as the supervisor wires it."""

    view: ViewDeps
    sessions: Sessions
    chat: ChatDeps
    confirm: ConfirmDeps
    approve: ApprovalDeps


def app_parts(world: World, *, wait_s: float = 0.3) -> AppParts:
    store, clock = world.store, world.clock
    ctx = owner_ctx()
    undos = SkillUndos(clock)
    desk = ConfirmationDesk(
        store,
        clock,
        OWNER,
        skill_undos=undos,
        sites=SitesService(SiteRegistry(store), clock),
        tools=ToolsService(store, clock, mode="fixture", actions=SourceActions(store, clock)),
    )
    codes = AppCodes(clock)
    answered = AnsweredRecords(clock)
    desk.add_listener(codes.purge_subjects)
    chat = ChatDeps(
        log=ConversationLog(store, clock),
        store=store,
        ctx=ctx,
        clock=clock,
        connection=lambda: InterfaceConnection(InterfaceState.OK, CONTROL),
        recovering=lambda: False,
        wake=lambda: None,
        note_language=lambda *_: None,
        minimal=lambda: False,
        per_hour=50,
        cap_window=timedelta(hours=1),
        queue_window=timedelta(minutes=10),
        stale_after=timedelta(minutes=10),
        expired_after=timedelta(days=1),
        # The runtime's command runner over the same desk, so the app's task buttons (Track
        # this, Not needed, done) run for real here as they do under `john run`.
        commands=CommandRunner(
            store,
            OWNER,
            clock,
            RuntimeMode.FIXTURE,
            desk=desk,
            conversation=None,
            connection=lambda: None,
            owner_entity=lambda: None,
        ),
    )
    confirm = ConfirmDeps(
        desk=desk,
        ctx=ctx,
        clock=clock,
        codes=codes,
        answered=answered,
        rates=chat.rates,
        wait_s=wait_s,
    )
    approve = ApprovalDeps(
        approvals=InterfaceApprovals(store),
        service=ApprovalService(store),
        ctx=ctx,
        clock=clock,
        codes=codes,
        answered=answered,
        rates=chat.rates,
        wait_s=wait_s,
    )
    view = ViewDeps(
        store=store,
        ctx=ctx,
        clock=clock,
        settings=settings_for(world.work),
        db_path=world.work / "pa.db",
        runtime=lambda: RuntimeView(True, "running", None, ()),
        minimal=lambda: False,
        roles=role_names(),
    )
    return AppParts(view, Sessions(clock), chat, confirm, approve)


def dispatch_ready(store: Store, calendar: FakeCalendar, clock: VirtualClock) -> Any:
    """One outbox pass, as the runtime's: what the owner approved goes to the fake calendar."""
    adapters = {
        CapabilityId.CALENDAR_MOVE_EVENT: calendar,
        CapabilityId.CALENDAR_CREATE_EVENT: calendar,
    }
    return dispatch_approved(
        owner_ctx(),
        store,
        adapters,  # pyright: ignore[reportArgumentType] - the fake is an effect adapter
        clock,
        set(),
    )


__all__ = [
    "OWNER",
    "OWNER_NAME",
    "AppParts",
    "World",
    "app_parts",
    "dispatch_ready",
    "refresh",
    "reopen",
    "role_names",
    "seed",
    "settings_for",
]

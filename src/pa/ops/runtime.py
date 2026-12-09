"""`pa run`: the runtime supervisor (D3.7; AD-27 item 1).

One process holds the instance lock for one database and drives everything already built:
per-connection sync loops, the triage worker, the prepare task (the next step of each active
obligation revision, with effects proposed for the owner's approval; `pa.ops.prepare`), the ask
step (the owner's free-text questions, answered by the local model: D4.11), reminder delivery and
approved-effect dispatch through the Outbox, the owner channel poller, scheduled backups and the
receipt prune, and the refresh of the owner's trusted web sites (D5.7). It is the only process
that writes while it runs.

**Start-up order** (`open_runtime_store`, then `Supervisor.run`):

1. settings are given; 2. personal mode is refused unless `pa doctor`'s storage checks pass
(before any file is touched); 3. the instance lock; 4. the store is opened with the deletion
manifest; 5. `synchronise_on_open` applies the manifest; 6. `verify_identity`; then stranded
specialist claims and in-flight dispatches are recovered (this process now has exclusive
admission), `reapply_retractions` repairs any delete whose effects are missing (D3.14b), and the
loops start.

**Scheduling.** A sync task per active connection sleeps until the later of the sync state's
`next_due_at` (failure backoff, owned by `SyncRepository`) and a floor kept here: a run that
ended without publishing and without a batch still staging waits the provider's base interval,
so a repeated cursor expiry or an empty success can never hot-loop (the D3.9 deferral). A run
that left a batch staging resumes after a short delay (bounded streak); a lost race
(`stale_revision`) retries after the same delay and, five times in a row, is recorded as a failure
so the repository's backoff applies. The connection and sync state are re-read before every run.

**Failures.** Every loop is restarted with exponential backoff when a step raises anything but a
cancellation; the failure is logged without content and shown through `RuntimeHealth`. A backup
failure, a poller crash or a failing provider never stops the supervisor.

**Shutdown.** `request_stop` (or a cancelled main task, or SIGTERM through
`install_stop_signals`) stops new work, waits up to the grace period for work in flight, then
cancels the rest. Cancellation lands only at an `await`; no write transaction is ever open across
one (the repositories run their transactions synchronously), so a cancelled sync slice leaves its
staged batch for the next run to resume and publishes nothing. Blocking calls (Telegram HTTP,
backups, reminder delivery) run in worker threads and cannot be interrupted, so a stop waits for
the one in flight (a poll lasts `PA_RUN_TELEGRAM_POLL_TIMEOUT_S`). The lock is released last.

Everything here reads time from an injected `Clock` and sleeps through an injected function, so
tests drive it with a virtual clock.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import random
import re
import signal
import sqlite3
import sys
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

import anyio
import anyio.from_thread
import anyio.lowlevel
from anyio.abc import TaskGroup
from pydantic_ai.models import Model

from pa.action_workflows.idle import action_workflow_pass
from pa.action_workflows.services import ActionWorkflowServices
from pa.actions.adapters import EffectAdapter, OwnerChannelAdapter, send_hold
from pa.actions.outbox import Outbox
from pa.actions.proposals import ActionService
from pa.agents.chat import ChatAgent, ChatOutcome, fallback
from pa.agents.chat_state import TurnLimits
from pa.agents.hosted_wait import WaitReason
from pa.agents.llm import model_wait
from pa.agents.owner_facts import PassState, run_owner_facts_pass
from pa.agents.role_tools import ChatBudget
from pa.agents.runtime import recover_interrupted_specialist_claims
from pa.agents.skill_learner import LearnerState, run_skill_learner_pass
from pa.agents.voice import VoiceWriter
from pa.browser.sites import SIGN_IN_AGAIN, BrowserSites
from pa.channel.api_commands import CommandRunner
from pa.channel.briefing import BriefingOutcome, deliver_briefing, seconds_until_window
from pa.channel.commands import ConversationCommands
from pa.channel.confirmations import (
    ConfirmationPort,
    ConfirmationRequest,
    ConfirmationStatus,
    TelegramConfirmations,
)
from pa.channel.consent_notice import deliver_consent_notice
from pa.channel.edit_confirm import ChatEdits, HeldEdit, present_edit
from pa.channel.expired_notice import deliver_expired_notices
from pa.channel.held_changes import ConfirmationDesk
from pa.channel.inbound import (
    ANSWER_TEMPLATE,
    ASK_WINDOW,
    HELD_MAX_AGE,
    STALE_QUESTION_AFTER,
    deliver_held_replies,
    deliver_owner_answer,
    deliver_stored_answer,
    discard_held_answer,
    sweep_stale_answers,
)
from pa.channel.new_task_notices import NewTaskReport, deliver_new_task_notices
from pa.channel.notifications import deliver_due_reminders, notify_owner_payload
from pa.channel.quiet_hours import QuietHours, QuietHoursAdapter
from pa.channel.result_lines import not_done
from pa.channel.skill_confirm import LearnedSkill, SkillUndos
from pa.channel.skill_notices import TelegramSkillNotices
from pa.channel.status import (
    CLOSED_NOTE,
    TIDIED_NOTE,
    UNCHECKABLE_ACTION_SQL,
    closed_text,
    tidied_text,
)
from pa.channel.telegram import ChannelProbe, TelegramApiError
from pa.channel.tools_commands import TELEGRAM_CHANNEL
from pa.channel.transport_language import DEFAULT_LANGUAGE, TransportLanguages
from pa.channel.workflow_switch import offer_pending
from pa.connectors.base import RateLimited
from pa.connectors.calendar import CALENDAR_PROVIDER
from pa.connectors.sync import SyncRunner
from pa.core.canonical import stable_key
from pa.core.clock import Clock, SystemClock
from pa.core.ids import ActionId, ConnectionId, EntityId, EpisodeId, OwnerId, new_id
from pa.core.models import (
    LOCAL_OWNER_CONNECTION_ID,
    LOCAL_OWNER_PROVIDER,
    ActionPayload,
    ActionState,
    CapabilityId,
    ConnectionState,
    DispatchOutcome,
    EpisodeBudget,
    Job,
    JobState,
    OwnerInterface,
    PublishReceipt,
    RuntimeMode,
    SourceSyncState,
    TrustedChannel,
    TrustedContext,
    WindowLimits,
    issue_trusted_context,
)
from pa.core.ports import ObligationLinker, SourceAdapter
from pa.core.results import ErrorCategory, PaError
from pa.db.connection import Database
from pa.db.jobs import SITE_PROVIDER
from pa.db.retention import BodyRule, drop_processed_bodies
from pa.db.runs import RunRepository
from pa.db.store import Store
from pa.db.windows import WindowRepository
from pa.ingest.chat_gate import ChatGate
from pa.ingest.digest import DigestOutcome, digest_next_window
from pa.ingest.retraction import reapply_retractions
from pa.ingest.triage import SKIPPED_PREFIX
from pa.ingest.triage_fit import parse_fit_stage
from pa.ingest.triage_job import (
    MODEL_STAGE,
    process_triage_jobs,
    requeue_lost_call_windows,
    requeue_unfitted_windows,
)
from pa.memory.chunk_index import ChunkIndex
from pa.memory.chunks import Corpus
from pa.memory.conversation import (
    ConversationLog,
    Turn,
    ensure_local_owner_connection,
    turn_origin,
)
from pa.memory.dense import EmbedReport
from pa.memory.memory_index import MemoryIndex
from pa.memory.notes import OwnerNotes
from pa.memory.owner_profile import OwnerProfile
from pa.obligations.staleness import expire_unanswered, tidy_stale_on_arrival
from pa.ops.ask_compose import ChatParts, answer_chat
from pa.ops.backup import backup_before_upgrade, create_backup, instance_lock, list_backups
from pa.ops.config import ModelProvider, Settings
from pa.ops.deletion_manifest import (
    MANIFEST_FILE_NAME,
    ReapplyResult,
    open_deletion_manifest,
    synchronise_on_open,
)
from pa.ops.doctor import Status, check_admission, stored_hosted_key
from pa.ops.honing_run import HoningState, run_curator, run_honing
from pa.ops.install import owner_command
from pa.ops.logging import log_activity
from pa.ops.paths import DB_FILE_NAME, RUN_ACTIVE_MESSAGE, InstanceBusy, database_path
from pa.ops.prepare import (
    PrepareDeps,
    PrepareState,
    close_obligation_on_tap,
    dispatch_approved,
    prepare_next,
)
from pa.ops.run_status import MODEL_STATES, STATUS_FILE_SUFFIX, read_run_status
from pa.ops.secrets import SecretStore, open_windows_secret_store
from pa.ops.sources import CredentialMismatch, SourceRegistry
from pa.ops.storage import StorageGuard, find_repo_root
from pa.ops.tailscale import system_runner
from pa.skills.background import BackgroundState, ensure_learning_policy, run_background_pass
from pa.skills.registry import SkillRegistry
from pa.web.commands import SITES_PROPOSAL_TEMPLATE, SitesService
from pa.web.confirm import Binding
from pa.web.registry import RefreshStatus, SiteRegistry
from pa.web.wiring import WebServices
from pa.workflows.memory import ObservationCache, ObservationTtls, WorkflowMemory
from pa.workflows.research import FlightResearch, ResearchServices
from pa.workflows.store import WorkflowStore

__all__ = [
    "DB_FILE_NAME",
    "RUN_ACTIVE_MESSAGE",
    "AskDeps",
    "BlockingRunner",
    "ChannelState",
    "HoningDeps",
    "InstanceBusy",
    "LanguagePort",
    "OwnerChannelPort",
    "PollCountsPort",
    "PrepareDeps",
    "RuntimeHealth",
    "RuntimeParts",
    "StartupReport",
    "Supervisor",
    "TriageDeps",
    "TypingPort",
    "database_path",
    "install_stop_signals",
    "open_runtime_store",
    "read_run_status",
    "run_in_thread",
    "sync_now",
]

_LOG = logging.getLogger(__name__)


# Providers that are never a sync source. The Telegram connection is the control channel:
# its messages are commands, so they must never be staged as source events.
INTERFACE_PROVIDER = "telegram"  # the provider of the control connection
# The local owner connection (H1a-2) is the app and terminal identity, never a source either.
NON_SYNC_PROVIDERS = frozenset({INTERFACE_PROVIDER, LOCAL_OWNER_PROVIDER})
_GOOGLE_PROVIDERS = frozenset({"gmail", CALENDAR_PROVIDER})
# Providers whose adapters raise fixed sentences only (never source text): a failure may show one.
_FIXED_TEXT_PROVIDERS = _GOOGLE_PROVIDERS | {"whatsapp"}


def is_non_sync_provider(provider: str) -> bool:
    """Normalised, so " Telegram" cannot slip past the denylist."""
    return provider.strip().casefold() in NON_SYNC_PROVIDERS


SITE_NOTICE_CHECK_S = 600.0  # sign-outs are found by reads (every 30 min); ten minutes is prompt
DISCOVER_INTERVAL_S = 30.0  # how often new or re-activated connections are picked up
MAX_SLEEP_S = 60.0  # a sync task re-reads its connection at least this often (pause, revoke)
STALE_FAILURE_LIMIT = 5  # lost races in a row that count as a failed sync
RESUME_STREAK_LIMIT = 50  # slices in a row that may resume sooner than the base interval
BACKOFF_BASE_S = 1.0  # restart delay of a failing loop, doubling to the cap
BACKOFF_CAP_S = 60.0
POLL_MIN_GAP_S = 1.0  # a poll that returns sooner than this is followed by a pause
BACKUP_RETRY = timedelta(hours=1)
BACKUP_MAX_SLEEP_S = 3600.0
RECONCILE_BATCH = 10
RECONCILE_FIRST_DELAY_S = 30.0
RECONCILE_CAP_S = 3600.0
INDEX_IDLE_S = 30.0  # the index pass when nothing was indexed or embedded the last time
INDEX_BATCHES = 4  # chunking batches (up to MAX_INDEX_BATCH events each) in one pass
INDEX_HEALTH = "index_missing_personal"
UPDATES_HEALTH = "channel_updates"
WEB_HEALTH = "web_sites"
WEB_EMBED_ROUNDS = 4  # embedding passes after one refresh, each under the model lock on its own
TRIAGE_LEASE = timedelta(minutes=3)
TRIAGE_UNAVAILABLE_WAIT_S = 60.0  # the look after a model that was not reachable
# A model that answers with an error costs the window that met it (a call that may have reached
# the model is never repeated), so each further look waits twice as long, up to this.
TRIAGE_FAILING_MAX_WAIT_S = 900.0
# A window that failed inside the model call for one of these says something about the model,
# not only about the window, so the drain stops and looks again later with a growing pause.
# "Unavailable" is an error status, a dropped call or a timeout. "Invalid input" is a provider
# that refused the request itself (a hosted 400, 413 or 422): it may be this one window, or it
# may be every request (the provider changed what it accepts), and the two cannot be told
# apart from one answer. Stopping costs a pause in the first case and saves the backlog in the
# second. A bad answer (`verifier_failed`) is the window's own and does not stop anything.
_MODEL_FAULTS = frozenset(
    {
        (ErrorCategory.SOURCE_UNAVAILABLE.value, MODEL_STAGE),
        (ErrorCategory.INVALID_INPUT.value, MODEL_STAGE),
    }
)
HONING_STEP_S = 6 * 3600.0  # how often honing looks; each workflow is honed at most once a day
CURATOR_STEP_S = 24 * 3600.0  # the curator's sweep (D5.6c)
BRIEFING_TICK_S = 60.0  # how often the briefing step asks whether a briefing is owed
BRIEFING_EMPTY_TICK_S = 900.0  # an empty digest in the window is looked at again this often
BRIEFING_IDLE_CAP_S = 900.0  # the longest it sleeps when none is owed (clock or setting changes)
DIGEST_IDLE_S = 30.0  # the digest pass when no processed window is waiting
RETENTION_INTERVAL_S = 60.0  # how often processed message text that is due is dropped
CHANNEL_OPEN_RETRY_S = 60.0  # the owner channel not paired yet: look for a pairing this often
PROBE_IDLE_S = 300.0  # the channel probe's sleep while nothing is held; a good poll or send also
# releases a hold, so the probe is the backup and need not wake every outbox tick when idle
RETIRED_CHANNELS_KEPT = 3  # channels replaced by a reopen that stay open, unclosed, for a send
CHANNEL_REOPEN_S = 300.0  # a rejected token: open the channel again this slowly (a fixed token
# works without a restart; a wrong one costs one request every five minutes)
SYNC_BATCH_KEEP = timedelta(days=30)  # finished sync batches older than this are pruned
EXPIRED_REPLY_WINDOW = timedelta(days=1)  # a question older than this gets no late apology
EXPIRED_REPLY_BATCH = 20  # expired questions answered with one message
_WINDOW_HOLD = timedelta(milliseconds=WindowLimits().max_age_ms)  # a window is open at most this
REMINDER_WORKER = "pa_run_reminders"
EVENT_WORKER = "pa_run_events"
TRIAGE_WORKER = "pa_run_triage"
# Beside the database; see `_tidy_old_tasks`. v2 is the stricter past-due rule of 9 Nov, so the
# tidy runs once more for it even where v1 already ran.
TIDY_MARKER_SUFFIX = ".tidy_stale_on_arrival_v2"
HEARTBEAT_S = 120.0  # how often the status file is rewritten, so "last tick" is true (the quiet
# warning comes after 3 minutes; D4.12's idle-wake budget leaves room for only a slow extra step)
IDLE_CAP_S = 60.0  # a model-work step that finds nothing backs off to this, never beyond
ASK_IDLE_S = 30.0  # the ask step's fallback look for a stored question (the poller wakes it)
ASK_STALE_AFTER = STALE_QUESTION_AFTER  # an older question gets no late answer
LEARNER_CHECK_S = 600.0  # the skill learner asks whether a look is due this often (AD-33)
ACTION_WORKFLOW_CHECK_S = 300.0  # the idle pass of learned action workflows (AD-35)
SKILL_WORK_CHECK_S = 300.0  # drafting and testing a workflow alone asks this often (AD-33 part 2)
WORKFLOW_OFFER_CHECK_S = 300.0  # how often tested workflows are looked for (AD-33 part 2)
ASK_YIELD_S = 0.5  # background model work re-checks for a waiting question this often...
ASK_YIELD_MAX_S = 20.0  # ...for at most this long, so a stuck ask step cannot starve triage
ASK_MAX_ATTEMPTS = 2  # unexpected failures of one question before it gets the fixed reply
# With the voice on (D4.18) a question the model did not take is asked again, never answered
# by a fixed line: this long between looks while the model is down, and this many fresh tries
# when the model answered but its output could not be used.
ASK_MODEL_RETRY_S = 5.0
ASK_UNRELIABLE_TRIES = 3
VOICE_LOCK_WAIT_S = 90.0  # a notice waits this long for the model before it is tried later
ASK_RETRY_DELAY = timedelta(seconds=15)  # before the first retry; it grows with each try
_HELD_MINUTES = int(HELD_MAX_AGE.total_seconds() // 60)
ASK_DELIVERY_TRIES = 3  # passes that retry an answer the gateway provably did not send
TYPING_PERIOD_S = 4.0  # Telegram shows "typing..." for about five seconds per action
_BACKUP_STAMP = "%Y%m%dT%H%M%S%fZ"


# --- seams ------------------------------------------------------------------------------------


class BlockingRunner(Protocol):
    """Runs a blocking function without stalling the event loop. Production uses a worker
    thread; tests pass a function that calls it inline so time stays virtual."""

    def __call__[T](self, fn: Callable[[], T], /) -> Awaitable[T]: ...


async def run_in_thread[T](fn: Callable[[], T]) -> T:
    # Not abandoned on cancel: the thread may be inside a provider call or a backup, and
    # leaving it running while the store closes would be worse than waiting for it.
    return await anyio.to_thread.run_sync(fn)


@runtime_checkable
class VoicePort(Protocol):
    """An owner channel adapter whose notices can be said by the voice (D4.18)."""

    def set_voice(self, voice: Callable[[str, str], tuple[str | None, bool]] | None) -> None: ...

    def voice_for(self, payload: ActionPayload) -> Callable[[], ActionPayload] | None: ...


@runtime_checkable
class StopPort(Protocol):
    """An owner channel whose `/stop` reaches the supervisor's running turn (AD-38 H3)."""

    def set_stop(self, stop: Callable[[], bool]) -> None: ...


class OwnerChannelPort(Protocol):
    """The owner channel as the supervisor drives it (`TelegramChannel` satisfies it)."""

    @property
    def adapter(self) -> OwnerChannelAdapter: ...

    def prepare(self) -> object:
        """Blocking one-time check before the first poll; a `PaError` is a failed start."""
        ...

    def poll_once(self, timeout_s: int) -> int:
        """One blocking long poll and its batch; returns the number of updates."""
        ...

    def prune_receipts(self, now: datetime) -> int: ...

    def close(self) -> None: ...


@runtime_checkable
class TypingPort(Protocol):
    """An owner channel that can show "typing..." (`TelegramChannel`). Optional: a channel
    without it simply shows no indicator."""

    def send_typing(self) -> bool:
        """One best-effort typing action (blocking); never raises."""
        ...


@runtime_checkable
class PollCountsPort(Protocol):
    """An owner channel that counts what its poller could not handle (`TelegramChannel`):
    `errors` (updates that raised) and one entry per reason an update was dropped. Counts only,
    never content; shown on the `channel_updates` health line."""

    def poll_counts(self) -> Mapping[str, int]: ...


@runtime_checkable
class LanguagePort(Protocol):
    """An owner channel that remembers the language its transport reported for a message
    (`TelegramChannel.languages`). Optional: without it replies the code writes are English."""

    @property
    def languages(self) -> TransportLanguages: ...


@runtime_checkable
class BlockedPort(Protocol):
    """An owner channel that knows the owner blocked the bot (`TelegramChannel`, D11.3a). Optional:
    its fixed sentence is shown on the `owner_channel` health line until the owner writes again."""

    def blocked_note(self) -> str | None: ...


class ChannelState(StrEnum):
    """Where the owner channel stands, for the line `john run` prints after it starts."""

    OPEN = "open"
    NOT_CONFIGURED = "not_configured"  # no factory, or no bot token stored
    NOT_PAIRED = "not_paired"  # a token, but no paired owner chat yet
    FAILED = "failed"  # the factory raised; the supervisor keeps trying


@dataclass(frozen=True, slots=True)
class AskDeps:
    """What the ask step needs (D4.11, AD-30). `model` is the guarded local model, the same one
    triage uses; `chat_agent` is the static half of the chat agent's wiring (the context reader,
    the notes, the skills, the retrieval and the calendar adapter), from which each transport
    builds its `ChatAgent`; `log` and `profile` are the conversation memory (`profile` is kept for
    what `/forget chat` erases). `minimal_replies` is `PA_TELEGRAM_MINIMAL_REPLIES`: a reply that
    supplied personal data sends only a pointer."""

    model: Model
    log: ConversationLog
    profile: OwnerProfile
    chat_agent: ChatParts
    minimal_replies: bool = False
    stale_after: timedelta = ASK_STALE_AFTER
    # Read the owner's answered chat messages for durable facts in idle time (D4.17f). On in the
    # personal wiring; a test with a scripted model leaves it off unless it is about this pass.
    owner_facts: bool = False
    # Where the Undo of a skill John AI learned waits for the owner's tap (AD-33). The same book
    # the Telegram tap handler holds. None: the learner is off (a fixture or evaluation run).
    skill_undos: SkillUndos | None = None
    # Where a task or note change of a tainted chat turn waits for the owner's tap (D4.20): the
    # book the Telegram tap handler holds (`SkillUndos.edits`), in every mode. None: not wired.
    chat_edits: ChatEdits | None = None
    # Learned action workflows (AD-35): drafted, checked and kept in idle time. None: off.
    action_workflows: ActionWorkflowServices | None = None
    # Where the learned notice finds the open Telegram channel (set at each look below).
    awf_channel: ChannelRef | None = None
    # `/workflows` over the same index and desk-backed offers (D7.6w); None: the null ones.
    awf_commands: WorkflowCommands | None = None


@dataclass(frozen=True, slots=True)
class TriageDeps:
    model: Model
    linker: ObligationLinker
    owner_handles: frozenset[str]
    # A content-free standing note about the linker (for example "owner alias not confirmed"),
    # shown beside the health lines; None while there is nothing to say.
    note: Callable[[], str | None] | None = None
    # Is a chat open to processing? The owner's exclusions, applied to text already staged
    # (D3.21). None: every window is processed.
    chat_gate: ChatGate | None = None


@dataclass(frozen=True, slots=True)
class BriefingDeps:
    """The morning briefing and the Sunday review (D6.9). `model` is the guarded local model the
    briefer template runs on; None sends the code-rendered list."""

    model: Model | None = None
    daily: bool = True
    weekly: bool = True


@dataclass(frozen=True, slots=True)
class HoningDeps:
    """Honing and the curator (D5.6c), personal mode only. `model` is the guarded local model the
    quarantined labeller runs on; None hones what code alone can (tightening) and leaves drifted
    steps alone."""

    model: Model | None = None


@dataclass(frozen=True, slots=True)
class RetentionDeps:
    """Process, then forget (D3.21, AD-31): which providers' message text is dropped after how
    long (`rules`), which providers' windows are digested first (`digest_providers`), and how to
    blank the bridge's transit copy of the text once the sync cursor passed it (`scrub_log`)."""

    rules: Mapping[str, BodyRule]
    digest_providers: frozenset[str] = frozenset()
    scrub_log: Callable[[int], None] | None = None
    # Chats the owner excluded, per provider, read on every pass: their stored text is dropped
    # without waiting for a digest that never runs (review B, M4). None: nothing is excluded.
    excluded: Callable[[], Mapping[str, frozenset[str]]] | None = None


@dataclass(slots=True)
class RuntimeParts:
    """What the supervisor is composed from. Tests inject fakes for every field; the real
    wiring (`pa.app`) builds them from the keyring and settings."""

    registry: SourceRegistry
    secrets: SecretStore | None = None  # the deletion-manifest key; None: the Credential Manager
    guard: StorageGuard | None = None  # None: the production storage checks
    triage: Callable[[Store], TriageDeps] | None = None
    owner_channel: Callable[[Store], OwnerChannelPort | None] | None = None
    # Is a bot token stored? Tells "not configured" from "not paired" when the factory returns
    # None. None: the answer is not known and the state is "not paired".
    telegram_configured: Callable[[], bool] | None = None
    effect_adapters: Mapping[CapabilityId, EffectAdapter] = field(default_factory=dict)
    # Why calendar changes are off right now (no consent, the account changed), or None; read each
    # outbox tick for the health lines. None: no calendar writer in this wiring.
    calendar_health: Callable[[], str | None] | None = None
    clock: Clock = field(default_factory=SystemClock)
    sleep: Callable[[float], Awaitable[None]] = field(default=anyio.sleep)
    blocking: BlockingRunner = field(default=run_in_thread)
    rng: random.Random | None = None
    poll_gap_s: float = (
        POLL_MIN_GAP_S  # a poll that returns sooner than this is followed by a pause
    )
    # Called with the opened store, before anything else uses it (also by `pa sync --now`), so a
    # source factory that needs the store (the WhatsApp echo lookup) can be handed it.
    on_store: Callable[[Store], None] | None = None
    # Send the owner one content-minimal notice for each obligation triage creates (D3.14b). The
    # real wiring turns it on; the supervisor tests that count every message a world sends leave
    # it off, so they keep measuring reminders only.
    announce_new_tasks: bool = False
    # The hybrid retrieval profile's chunk index with its dense lane, built for the opened store;
    # None (or a factory that returns None) is the lexical profile, which needs no index pass.
    index: Callable[[Store], ChunkIndex | None] | None = None
    # Prepare the next step of each active obligation revision once and propose effects for the
    # owner's exact approval (D6.7). Needs the owner channel; None leaves preparation off, which
    # the tests that count every model call or message rely on.
    prepare: Callable[[Store], PrepareDeps] | None = None
    # Answer the owner's free-text questions with the local model (D4.11). Needs the owner
    # channel; None (or a factory that returns None) leaves questions unanswered, which is what
    # the tests that count every model call or message rely on.
    ask: Callable[[Store], AskDeps | None] | None = None
    # The process's one trusted-sites service (D5.7): the plain-language `add_site` action gets it,
    # and so must the owner channel the same wiring builds, because the pending confirmation codes
    # live in it. None leaves that action off.
    sites: Callable[[Store], SitesService] | None = None
    # The owner's watched sites (AD-42): their `browser_site` source slot, the sign-out notice and
    # the chat's `site_read`. One instance per process, so one browser job runs at a time. None
    # leaves watched sites off.
    browser_sites: Callable[[Store], BrowserSites] | None = None
    # The process's one confirmation desk (AD-38 H1b): it lists and decides every held change for
    # the app, and the heartbeat sweeps it. None leaves the app's confirmation routes unwired.
    confirmations: Callable[[Store], ConfirmationDesk | None] | None = None
    # What the refresh task reads the owner's trusted sites with: the crawler over the real fetcher
    # and the reference index. None (or a factory that returns None) leaves the task off, which is
    # what fixture mode and the tests that must not fetch anything rely on.
    web: Callable[[Store], WebServices | None] | None = None
    # Digest the processed chat windows, then drop message text that was processed and is old
    # enough (D3.21). None leaves both off: no text is ever dropped, which is what the tests
    # that count every model call or read stored text rely on.
    retention: Callable[[Store], RetentionDeps | None] | None = None
    # Quiet hours (D6.9): non-urgent owner notices wait for the end of the window. None is off,
    # which the tests that count every message at a fixed time rely on; the real wiring reads
    # `PA_QUIET_START` and `PA_QUIET_END`.
    quiet_hours: QuietHours | None = None
    # The morning briefing and weekly review. Needs the owner channel; None leaves both off.
    briefing: Callable[[Store], BriefingDeps | None] | None = None
    # Daily honing of approved workflows and the curator's sweep (D5.6c). Personal mode only: the
    # supervisor ignores it in fixture mode. Neither writes an active version.
    honing: Callable[[Store], HoningDeps | None] | None = None


@dataclass(frozen=True, slots=True)
class StartupReport:
    connections_forgotten: int
    events_erased: int
    identity_entered_recovery: bool
    specialist_claims_retired: int = 0
    attempts_made_unknown: int = 0
    # Deletes whose obligations or actions the start-up pass still had to flag or cancel.
    retractions_reapplied: int = 0


# --- health -----------------------------------------------------------------------------------


@dataclass(slots=True)
class _Component:
    ok: bool = True
    detail: str = ""
    failures: int = 0
    last_ok_at: datetime | None = None


MODEL_FLUSH_S = 30.0


class RuntimeHealth:
    """Content-free state of each supervisor component: categories and class names only.

    `status_lines` is what `/status` shows beside the database counts. With a path, every
    change is also written to a small JSON file so a separate `pa status` can show it."""

    def __init__(self, clock: Clock, path: Path | None = None) -> None:
        self._clock = clock
        self._path = path
        self._items: dict[str, _Component] = {}
        self._written: tuple[str, ...] | None = None
        self._state = "starting"
        # The local model as this supervisor last found it (D11.9c seam c): the session's toolbar
        # reads it from the status file instead of asking Ollama. From the supervisor's own model
        # steps; no extra call is made for it.
        self._model: str | None = None
        self._model_at: datetime | None = None
        self._model_flushed_at: datetime | None = None

    def ok(self, name: str) -> None:
        item = self._items.setdefault(name, _Component())
        item.ok, item.detail, item.failures = True, "", 0
        item.last_ok_at = self._clock.now()
        self._flush()

    def fail(self, name: str, detail: str) -> None:
        item = self._items.setdefault(name, _Component())
        item.ok, item.detail = False, detail
        item.failures += 1
        self._flush()

    def note(self, name: str, detail: str) -> None:
        """A standing fact that is not a failure (a component that is not configured)."""
        item = self._items.setdefault(name, _Component())
        item.ok, item.detail, item.failures = True, detail, 0
        self._flush()

    def clear(self, name: str) -> None:
        if self._items.pop(name, None) is not None:
            self._flush()

    def failing(self, name: str) -> bool:
        item = self._items.get(name)
        return item is not None and not item.ok

    def set_state(self, state: str) -> None:
        self._state = state
        self._flush(force=True)

    def set_model(self, state: str) -> None:
        """Record what the last model step found: `resident`, `loading` or `unavailable`. The
        file is rewritten when the state changes and otherwise at most every `MODEL_FLUSH_S`, so
        a busy queue does not rewrite it on every call."""
        if state not in MODEL_STATES:
            return
        now = self._clock.now()
        changed = state != self._model
        self._model, self._model_at = state, now
        flushed = self._model_flushed_at
        if changed or flushed is None or (now - flushed).total_seconds() >= MODEL_FLUSH_S:
            self._flush(force=True)

    @property
    def model_state(self) -> str | None:
        """What the last model step found (`resident`, `loading`, `unavailable`), or None."""
        return self._model

    def model_starting(self) -> None:
        """A model step is about to run: `loading` unless the model is known to be resident."""
        if self._model != "resident":
            self.set_model("loading")

    def touch(self) -> None:
        """A heartbeat: rewrite the status file although no line changed, so `updated_at` says
        when the supervisor last proved it was alive (`john status` shows it as "last tick")."""
        self._flush(force=True)

    def status_lines(self) -> tuple[str, ...]:
        now = self._clock.now()
        lines: list[str] = []
        for name in sorted(self._items):
            item = self._items[name]
            if not item.ok:
                seen = "never ok" if item.last_ok_at is None else f"last ok {_age(now, item)}"
                lines.append(f"{name}: failing ({item.detail} x{item.failures}, {seen})")
            elif item.detail:
                lines.append(f"{name}: {item.detail}")
        return tuple(lines)

    def _flush(self, *, force: bool = False) -> None:
        lines = self.status_lines()
        if self._path is None or (lines == self._written and not force):
            return
        self._written = lines
        body: dict[str, object] = {
            "state": self._state,
            "updated_at": self._clock.now().isoformat(),
            "heartbeat_s": int(HEARTBEAT_S),
            "lines": list(lines),
        }
        if self._model is not None and self._model_at is not None:
            body["model"] = {"state": self._model, "checked_at": self._model_at.isoformat()}
            self._model_flushed_at = self._clock.now()
        temporary = self._path.with_name(self._path.name + ".partial")
        try:
            temporary.write_text(json.dumps(body, sort_keys=True), encoding="utf-8")
            temporary.replace(self._path)
        except OSError:
            _LOG.warning("could not write the run status file")


def _age(now: datetime, item: _Component) -> str:
    seconds = 0 if item.last_ok_at is None else max(0, int((now - item.last_ok_at).total_seconds()))
    for unit, size in (("d", 86_400), ("h", 3_600), ("min", 60)):
        if seconds >= size:
            return f"{seconds // size} {unit} ago"
    return f"{seconds} s ago"


# --- start-up ---------------------------------------------------------------------------------


def _require_database_under_data_dir(settings: Settings, db_path: Path) -> None:
    """In personal mode the database must live under the data directory, because the storage
    gate checked that directory and the deletion manifest is paired with it. `--db` elsewhere
    would run on an unchecked volume. Fixture mode leaves the path free."""
    if settings.mode is not RuntimeMode.PERSONAL:
        return
    try:
        data_dir = settings.data_dir.expanduser().resolve()
        target = db_path.expanduser().resolve()
    except OSError:
        raise PaError(
            ErrorCategory.PERMISSION_DENIED, "personal mode: the database path cannot be resolved"
        ) from None
    if data_dir not in target.parents:
        raise PaError(
            ErrorCategory.PERMISSION_DENIED,
            "personal mode runs only a database under the data directory",
        )


def _require_admission(settings: Settings, guard: StorageGuard | None) -> None:
    """Personal mode runs only if `pa doctor`'s storage checks pass. Fixture mode runs none."""
    checks = check_admission(
        settings,
        guard if guard is not None else StorageGuard.production(repo_root=find_repo_root()),
    )
    failed = [c for c in checks if c.status is Status.FAIL]
    if failed:
        raise PaError(
            ErrorCategory.PERMISSION_DENIED,
            "personal mode refused, failed checks: "
            + "; ".join(f"{c.name}: {c.detail}" for c in failed),
        )


def take_instance_lock(stack: ExitStack, db_path: Path) -> None:
    """The instance lock, then the terminal's model lock: `john run` owns the model for its whole
    life, so a terminal turn in flight refuses the start instead of sharing the GPU and having
    its calendar write marked `unknown` by recovery."""
    from pa.cli.lazy_ask import MODEL_LOCK_NAME  # local: pa.cli pulls in runtime

    try:
        stack.enter_context(instance_lock(db_path))
        stack.enter_context(instance_lock(db_path.with_name(MODEL_LOCK_NAME)))
    except PaError as exc:
        if exc.category is ErrorCategory.SOURCE_UNAVAILABLE:
            raise InstanceBusy(exc.category, exc.failure.message) from None
        raise


def open_runtime_store(
    settings: Settings,
    parts: RuntimeParts,
    db_path: Path,
    stack: ExitStack,
    now: datetime,
) -> tuple[Store, ReapplyResult, bool]:
    """Steps 2-6 of the start-up order. Everything opened is registered on `stack`, so the
    store closes before the lock is released whatever fails later."""
    _require_database_under_data_dir(settings, db_path)
    _require_admission(settings, parts.guard)
    take_instance_lock(stack, db_path)
    secrets = parts.secrets if parts.secrets is not None else open_windows_secret_store()
    manifest = open_deletion_manifest(settings.data_dir / MANIFEST_FILE_NAME, secrets)
    existing = db_path.exists() and db_path.stat().st_size > 0
    database = Database(db_path, migrate=False)
    store = Store(database, manifest)
    stack.callback(store.close)
    if database.pending is not None:
        # The one place an existing database is upgraded (DR1c): the lock is held, so no other
        # `john run` upgrades at once (a terminal `john` may still hold an old store open; its
        # writer refuses the next write once the schema moved), and the restorable copy comes
        # first. A failed backup raises before the migration, so nothing has changed.
        found, supported = database.pending
        taken = backup_before_upgrade(
            store, settings.data_dir / "backups", now=now, keep=settings.run_backup_keep
        )
        _LOG.info(
            "database schema upgrade: version %d to %d, %s",
            found,
            supported,
            "backup taken first" if taken is not None else "an earlier backup already covers it",
        )
        database.upgrade()
    if manifest.unusable_entries:
        _LOG.warning(
            "the deletion manifest key was replaced: %d earlier entries no longer match, so "
            "erased text can return from an older backup",
            manifest.unusable_entries,
        )
    # The manifest first: whatever it lists is erased before the identity check can enter
    # recovery or any loop can read the database.
    reapplied = synchronise_on_open(store, manifest, settings.mode, now)
    entered = store.recovery.verify_identity(existing=existing, now=now)
    if parts.on_store is not None:
        parts.on_store(store)
    return store, reapplied, entered


# --- the supervisor ---------------------------------------------------------------------------


@dataclass(slots=True)
class _SyncTask:
    not_before: datetime | None = None  # runtime floor: a run never starts earlier
    stale: int = 0  # lost races in a row
    resumes: int = 0  # staging slices in a row
    logged: str | None = None  # the last activity code written, so a quiet source logs once


class _IdleBackoff:
    """The sleep of a polling step that found nothing: the configured period right after work,
    then doubling to `IDLE_CAP_S`. A step that is woken by in-process events (a sync that
    published) does not need a fast poll for them, and an idle `pa run` should not open a
    database connection every few seconds for days."""

    def __init__(self) -> None:
        self._idle_passes = 0

    def busy(self) -> None:
        self._idle_passes = 0

    def idle(self, base: float, *, hold: bool = False) -> float:
        """The next sleep. `hold` keeps the configured period (work is known to be due soon)."""
        self._idle_passes += 1
        if hold:
            return base
        return min(max(base, IDLE_CAP_S), base * 2 ** min(self._idle_passes - 1, 16))


if TYPE_CHECKING:
    # Not imported at run time: the app's views pull in the terminal's view models, and a
    # module-level import would make a cycle through `pa.cli`.
    from anyio.lowlevel import EventLoopToken

    from pa.action_workflows.commands_service import WorkflowCommands
    from pa.appserver.approve import ApprovalDeps
    from pa.appserver.auth import Sessions
    from pa.appserver.chat import ChatDeps, InterfaceConnection
    from pa.appserver.confirm import ConfirmDeps
    from pa.appserver.devices import Devices
    from pa.appserver.remote import RemoteControl
    from pa.appserver.server import LanListener
    from pa.appserver.setup import Jobs, SetupDeps
    from pa.ops.awf_wiring import ChannelRef


def _need[T](value: T | None) -> T:
    """A component the start-up order guarantees; None here is a programming error."""
    if value is None:
        raise RuntimeError("the supervisor component is not set up")
    return value


def _backoff(failures: int) -> float:
    return min(BACKOFF_CAP_S, BACKOFF_BASE_S * 2 ** max(0, min(failures - 1, 20)))


# A message may be shown only if it is plainly a short sentence of ordinary words: no URL, query
# string, path, quote or newline, no run of letters and digits long enough to be a token, and no
# digits at all except an HTTP status (a three-digit number after "HTTP" or "status"). The
# clients' own messages are fixed text; this check is the backstop if one ever is not.
_SAFE_MESSAGE = re.compile(r"[A-Za-z0-9 ().,;-]{1,160}")
_TOKEN_LIKE = re.compile(r"[A-Za-z0-9_-]{24,}")
_HTTP_STATUS = re.compile(r"\b(?:HTTP|status) [1-5][0-9]{2}\b")


def _safe_message(message: str) -> str | None:
    if _SAFE_MESSAGE.fullmatch(message) is None or _TOKEN_LIKE.search(message):
        return None
    if re.search(r"[0-9]", _HTTP_STATUS.sub("", message)):
        return None  # a number that is not a status: an ID, a count, part of a token
    return message


def _detail(exc: BaseException, *, message: bool = False) -> str:
    """What a failure shows: a category or a class name. The fixed message of a Telegram client
    failure is added (it names the request and the exception class, which makes a DNS, proxy or
    firewall problem visible), and so is `message=True` for a caller that knows its errors carry
    fixed text (the Google and WhatsApp sync paths); either way only if it passes `_safe_message`.
    Any other message may carry source or provider content and is never shown."""
    if isinstance(exc, TelegramApiError) and exc.conflict:
        return "409 conflict: a webhook or another poller is using this bot"
    if isinstance(exc, PaError):
        if message or isinstance(exc, TelegramApiError):
            shown = _safe_message(exc.failure.message)
            if shown is not None:
                return f"{exc.category.value}: {shown}"
        return exc.category.value
    return type(exc).__name__


@dataclass(frozen=True, slots=True)
class _Composed:
    """One question's reply, ready to store and send: the text, the sources it was built from
    (`event:`, `obligation:`, `fact:` references) and a content-free plan (outcome and counts)."""

    text: str
    cited: tuple[str, ...]
    plan: dict[str, object]
    # What is sent when it differs from what the conversation keeps: an approval request carries
    # a one-use nonce. It travels in the notify_owner payload (outbox.py redacts it once settled)
    # and in `_undelivered` until delivered; never in the log, plan, cited set or model context.
    send_text: str | None = None
    # The notice template of `send_text` when it is an approval request (D4.15); None: an answer.
    template: str | None = None
    # Confirmations the owner is asked for with a tap (AD-30 5.2). The transport shows them;
    # nothing here does until D4.17a's button sender is merged.
    confirmations: tuple[ConfirmationRequest, ...] = ()
    # A message for the owner alone (a one-use code), sent after the reply with `private_template`.
    private_text: str | None = None
    private_template: str | None = None
    # The compact span list of `text` when it is sent as it is (`owner_text.encode_format`).
    format: str | None = None
    # Task and note changes of a tainted chat turn, held for the owner's tap (D4.20).
    edits: tuple[HeldEdit, ...] = ()


class Supervisor:
    """`pa run`. Build it inside the running event loop (it creates anyio events), then
    `await run()`."""

    def __init__(
        self,
        settings: Settings,
        parts: RuntimeParts,
        *,
        owner: OwnerId,
        db_path: Path | None = None,
        announce: Callable[[str], None] | None = None,
        app_sessions: Sessions | None = None,
    ) -> None:
        self._announce = announce
        # The app's signed-in browsers, kept across an app-asked restart so the app stays in.
        self.app_sessions = app_sessions
        self.restart_requested = False
        self._loop: EventLoopToken | None = None
        self._settings = settings
        self._parts = parts
        self._clock = parts.clock
        self._owner = owner
        self._db_path = db_path if db_path is not None else database_path(settings)
        self._ctx = issue_trusted_context(owner, TrustedChannel.WORKER, settings.mode)
        self.health = RuntimeHealth(
            parts.clock, self._db_path.with_name(self._db_path.name + STATUS_FILE_SUFFIX)
        )
        self.started = anyio.Event()
        self._stop = anyio.Event()
        self._stopping = False
        self._busy = 0
        self._idle = anyio.Event()
        self._idle.set()
        self._store: Store | None = None
        self._tg: TaskGroup | None = None
        self._runner: SyncRunner | None = None
        self._triage: TriageDeps | None = None
        self._retention: RetentionDeps | None = None
        self._index: ChunkIndex | None = None
        self._prepare: PrepareDeps | None = None
        self._research: FlightResearch | None = None  # the ladder, bound to this store (D5.6f)
        self._research_indexed = False  # the workflow index was rebuilt in this process
        self._prepare_state = PrepareState()
        self._memory_epoch: int | None = None  # the context epoch the memory index matches
        self._prepare_failures = 0
        self._prepare_unreachable = False  # the last model-bound preparation was refused
        self._prepare_waiting = False  # the hosted model was not taking calls at the last look
        self._waiting: dict[str, WaitReason] = {}  # pass name -> why it is waiting, for the log
        self._triage_model_failures = 0  # looks in a row that ended on a failing model
        self._triage_idle = _IdleBackoff()
        self._prepare_idle = _IdleBackoff()
        self._triage_wake = anyio.Event()
        self._prepare_wake = anyio.Event()
        # Until this instant a quiet triage pass keeps its configured period: a window admitted
        # (or left open by an earlier run) closes on its own clock and the pass that closes it
        # must not be late. Set in `_start` and after each admission.
        self._window_hold_until: datetime | None = None
        # Windows the old size rule refused get their one retry when the worker first runs.
        self._fit_requeued = False
        self._ask: AskDeps | None = None
        self._briefing: BriefingDeps | None = None
        self._honing: HoningDeps | None = None
        self._honing_state = HoningState()
        self._sites: SitesService | None = None
        self.browser_sites: BrowserSites | None = None
        self._desk: ConfirmationDesk | None = None
        self._command_runner: CommandRunner | None = None
        # The phone listener and the paired devices, set when the app is built (AD-39).
        self._lan: tuple[LanListener | None, Devices | None] = (None, None)
        # Its bound address while it serves, recorded in `listening.json` for the phone link.
        self._lan_address: str | None = None
        self._remote: RemoteControl | None = None
        # The app's setup jobs (their own threads): a stop waits for them within its grace.
        self._setup_jobs: Jobs | None = None
        self._web: WebServices | None = None
        # One chat agent per (control connection, chat) a turn carries: the Telegram chat, the
        # app's resource, the terminal's. All are built from the one `ChatParts` (AD-38 R1) and
        # all are dropped when the channel is reopened.
        self._chat_agents: dict[tuple[str, str], ChatAgent] = {}
        # The language the app server noted for an app or terminal question, by transport
        # message ID. A rebind of the Telegram channel never touches it.
        self._api_languages = TransportLanguages()
        # The ask task starts once, from `_serve`, whether or not a channel is open.
        self._ask_started = False
        # The transport language of a stored Telegram question (`from.language_code`), for the
        # fixed texts code writes itself. `_bind_language` points it at the channel's own map
        # when the channel has one; English until then, after a restart and for a message it
        # never saw.
        self._telegram_language: Callable[[Turn], str | None] = lambda turn: None
        self._confirmations: ConfirmationPort | None = None
        # The adapter the cached port was built for: a turn that took another channel (a reopen
        # in the middle of it) never reuses a port that sends through the wrong adapter.
        self._confirmations_adapter: object | None = None
        self._ask_ctx = issue_trusted_context(owner, TrustedChannel.OWNER_CHAT, settings.mode)
        self._ask_attempts: dict[int, int] = {}
        self._ask_unreliable: dict[int, int] = {}
        # The turn `_answer` is running, for the activity line and `/stop` (AD-38 H2b, H3). One
        # slot, since `_answer` runs one at a time from the ask step. It is set before the model
        # lock, so a `/stop` while a background pass holds the lock ends the turn at its first call.
        self._active: tuple[str, ChatBudget] | None = None
        self._voice: VoiceWriter | None = None
        self._voice_failed = False
        self._ask_wake = anyio.Event()
        self._facts_wake = anyio.Event()
        self._facts_state = PassState()
        self._learner_state = LearnerState()
        self._background_state = BackgroundState()
        # The worker acts on nobody's approval: it drafts and tests, and the registry refuses it
        # an activation. Only the owner's Switch-on tap (`pa.channel.workflow_switch`) activates.
        self._worker_ctx = issue_trusted_context(owner, TrustedChannel.WORKER, settings.mode)
        # Held or provably unsent answers, by message ID: (stored action ID, tries, next try,
        # queued at). Never the text: it stays in the stored action, where an erasure can reach
        # it, and a retry reads that row before it sends anything.
        self._undelivered: dict[str, tuple[str, int, datetime, datetime]] = {}
        self._settled_effects: set[str] = set()
        # Expired approvals whose notice is held or deferred: retried on the next pass.
        self._expired_to_tell: tuple[str, ...] = ()
        # One local model, one GPU job at a time: triage, preparation and the owner's questions
        # take turns. Public so any model step takes the same `Supervisor.model_lock`.
        self.model_lock = anyio.Lock()
        self._channel: OwnerChannelPort | None = None
        self.channel_state = ChannelState.NOT_CONFIGURED
        self._channel_failure: str | None = None  # the category of a failed open
        self._channel_failing_logged = False  # `channel_failing` is logged once per streak
        self._channel_tasks_started = False
        self._poll_stopped = False  # the poller met a rejected token and waits to open again
        self._owned_channels: list[OwnerChannelPort] = []
        self._sync_tasks: set[ConnectionId] = set()
        # Health and log labels: `provider:<ordinal>`, never the connection ID (for the Telegram
        # control connection that ID carries the bot ID).
        self._labels: dict[ConnectionId, str] = {}
        self._ordinals: dict[str, int] = {}
        self._sync_slots = anyio.Semaphore(settings.run_sync_concurrency)
        self._rng = parts.rng if parts.rng is not None else random.Random()  # noqa: S311 - jitter only
        self._prepared = False
        self._reconcile_at: dict[str, tuple[datetime, float]] = {}
        # The outbox health line after a message ran out of attempts: it stays failing until a
        # later pass delivers one, because the exhausted message is not looked at again.
        self._outbox_failed: str | None = None
        self.startup: StartupReport | None = None

    @property
    def store(self) -> Store:
        if self._store is None:
            raise RuntimeError("the supervisor has not started")
        return self._store

    @property
    def ctx(self) -> TrustedContext:
        return self._ctx

    def workflow_memory(self, workflows: WorkflowStore, *, dense: bool = True) -> WorkflowMemory:
        """Workflow memory over this process's chunk index: found by meaning under the hybrid
        profile (the index has its dense lane), keyword search under the lexical one (D5.6e).
        `dense=False` is keyword-only whatever the profile (the flight research uses it: a query
        embedding is a GPU job and the research runs outside the model lock)."""
        return WorkflowMemory(
            self.store, workflows, self._clock, chunks=self._index if dense else None
        )

    def observation_cache(self, *, dense: bool = True) -> ObservationCache:
        """The observation cache with the configured times to live (D5.6e). `dense=False` keeps
        its writes from touching the embedder."""
        s = self._settings
        ttls = ObservationTtls(
            flight_offers=timedelta(minutes=s.observation_ttl_offers_min),
            prices_availability=timedelta(minutes=s.observation_ttl_prices_min),
            deadlines=timedelta(hours=s.observation_ttl_deadlines_h),
            opening_hours=timedelta(hours=s.observation_ttl_hours_h),
        )
        return ObservationCache(
            self.store, self._clock, chunks=self._index if dense else None, ttls=ttls
        )

    def request_stop(self) -> None:
        """Ask for a graceful stop. Call it from the event loop's thread. A stop that arrives
        during a restart's grace period wins: the owner pressed Ctrl-C, so nothing starts again."""
        self.restart_requested = False
        self._stop.set()

    def _stop_for_restart(self) -> None:
        if not self._stop.is_set():  # a stop already asked for stays a stop
            self.restart_requested = True
        self._stop.set()

    def request_restart(self) -> None:
        """Ask for a graceful stop after which `john run` starts again with the saved settings
        (the app's restart, AD-40). Call it from a worker thread of this loop, as a confirmed
        setup change runs."""
        if self._loop is None:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "john run is not running")
        anyio.from_thread.run_sync(self._stop_for_restart, token=self._loop)

    async def run(self) -> None:
        """Start, serve until a stop is requested, shut down and release the lock. A refused
        start (`PaError`) raises before any loop runs and leaves nothing held."""
        self._loop = anyio.lowlevel.current_token()
        with ExitStack() as stack:
            self._start(stack)
            try:
                await self._serve()
            finally:
                self.health.set_state("stopped")
                log_activity("run", "stopped")

    # --- start ------------------------------------------------------------------------------

    def _start(self, stack: ExitStack) -> None:
        now = self._clock.now()
        store, reapplied, entered = open_runtime_store(
            self._settings, self._parts, self._db_path, stack, now
        )
        self._store = store
        claims = recover_interrupted_specialist_claims(store, self._ctx)
        attempts = Outbox(store).recover_in_flight(self._ctx, now)
        # One short transaction, no model or network call: repairs a database whose deletes were
        # backfilled as retractions without their effects (migration 019), and finds nothing to
        # do on every later start.
        retractions = reapply_retractions(store, self._ctx)
        # Web text no registered site accounts for (a crash between a removal and its erasure) is
        # never served; this erases it. One short transaction, nothing to do on a clean start.
        stray = SiteRegistry(store).sweep_unaccounted(self._ctx)
        if stray:
            _LOG.info("web pages without a registered site erased: %d", stray)
        self.startup = StartupReport(
            connections_forgotten=reapplied.connections_forgotten,
            events_erased=reapplied.events_erased,
            identity_entered_recovery=entered,
            specialist_claims_retired=claims,
            attempts_made_unknown=attempts,
            retractions_reapplied=len(retractions),
        )
        self._runner = SyncRunner(store.sync, store.jobs, rng=self._parts.rng)
        self._window_hold_until = now + _WINDOW_HOLD
        self._tidy_old_tasks(now)
        if self._parts.triage is not None:
            self._triage = self._parts.triage(store)
        if self._parts.index is not None:
            self._index = self._parts.index(store)
        if self._parts.retention is not None:
            self._retention = self._parts.retention(store)
        if self._parts.prepare is not None:
            self._prepare = self._parts.prepare(store)
            if self._index is not None:
                # The configured profile decides; an index under the lexical profile is unused.
                self._prepare = replace(
                    self._prepare,
                    retrieval_profile=self._settings.retrieval_profile,
                    chunks=self._index,
                )
            self._bind_research(store)
        if self._parts.ask is not None:
            self._ask = self._parts.ask(store)
        if self._parts.briefing is not None:
            self._briefing = self._parts.briefing(store)
        if self._parts.honing is not None and self._settings.mode is RuntimeMode.PERSONAL:
            self._honing = self._parts.honing(store)
        if self._parts.sites is not None:
            self._sites = self._parts.sites(store)
        if self._parts.browser_sites is not None:
            watched = self._parts.browser_sites(store)
            self.browser_sites = watched
            ctx = self._ctx
            self._parts.registry.register(
                SITE_PROVIDER, lambda connection: watched.adapter(ctx, connection)
            )
        if self._parts.confirmations is not None:
            self._desk = self._parts.confirmations(store)
        if self._parts.web is not None:
            self._web = self._parts.web(store)
        # Channels are closed with the store, whenever they were opened (a failed start is
        # retried while the supervisor runs).
        stack.callback(self._close_channels)
        try:
            opened = self._build_channel()
        except Exception as exc:  # a paused pairing or a keyring fault must not stop pa run
            self._channel_open_failed(exc)
        else:
            # Nothing else runs yet, so the keyring may be read here, on the loop thread.
            self._channel_opened(
                opened, True if opened is not None else self._telegram_configured()
            )
        self.health.set_state("running")
        log_activity("run", "started")

    # --- the owner channel: open, retry, replace ----------------------------------------------

    def _build_channel(self) -> OwnerChannelPort | None:
        """Call the factory (blocking: it reads the keyring and the database). Raises what it
        raises; None means no pairing."""
        factory = self._parts.owner_channel
        return None if factory is None else factory(self.store)

    def _telegram_configured(self) -> bool:
        """Is a bot token stored? Reads the keyring (blocking). With no factory there is no
        Telegram to configure; an unreadable keyring says nothing, so a token is assumed."""
        if self._parts.owner_channel is None:
            return False
        try:
            check = self._parts.telegram_configured
            return check is None or check()
        except Exception:
            return True

    def _channel_opened(self, channel: OwnerChannelPort | None, configured: bool = True) -> None:
        """Record the outcome of an open that did not raise: a channel, or the reason there is
        none: `configured` is whether a token is stored (no token: not configured, otherwise not
        paired). The caller reads it, off the event loop once the loops run."""
        if channel is not None:
            self._channel = channel
            self._owned_channels.append(channel)
            self._bind_language(channel)
            self._bind_voice(channel)
            self._bind_stop(channel)
            self.channel_state = ChannelState.OPEN
            self._channel_failure = None
            self._channel_failing_logged = False
            self.health.clear("owner_channel")
            return
        if configured:
            self.channel_state = ChannelState.NOT_PAIRED
            self.health.note("owner_channel", "not paired")
        else:
            self.channel_state = ChannelState.NOT_CONFIGURED
            self.health.note("owner_channel", "not configured")

    def _channel_open_failed(self, exc: Exception) -> None:
        """The factory raised. The detail is shown like any failure's; the retry is the caller's
        (`_start` leaves it to the open task, which `_forever` backs off)."""
        _LOG.warning("the owner channel could not be opened (%s)", type(exc).__name__)
        self.channel_state = ChannelState.FAILED
        self._channel_failure = (
            exc.category.value if isinstance(exc, PaError) else type(exc).__name__
        )
        self.health.fail("owner_channel", _detail(exc))
        self._log_channel_failing()

    def _log_channel_failing(self) -> None:
        if not self._channel_failing_logged:
            self._channel_failing_logged = True
            log_activity("run", "channel_failing")

    def _close_channels(self) -> None:
        channels, self._owned_channels = self._owned_channels, []
        for channel in channels:
            channel.close()

    def _announcement(self) -> str | None:
        """The one line `john run` prints after "started" when Telegram is not working, with the
        command that fixes it; None when the channel is open."""
        onboard = owner_command("onboard", "telegram")
        match self.channel_state:
            case ChannelState.OPEN:
                return None
            case ChannelState.NOT_CONFIGURED:
                return (
                    "Telegram not configured: Telegram is off; the app and the terminal still "
                    f"answer. Fix: {onboard}"
                )
            case ChannelState.NOT_PAIRED:
                return (
                    "Telegram not paired: Telegram is off; the app and the terminal still "
                    f"answer. Fix: {onboard}"
                )
            case ChannelState.FAILED:
                return (
                    f"Telegram failed to open: {self._channel_failure}. John AI keeps trying. "
                    f"Fix: {owner_command('telegram', 'status')}"
                )

    async def _open_channel_step(self) -> float | None:
        """Open the owner channel again after a start that had none, and start the tasks that
        need it. Ends (returns None) once it is open. A raised failure goes to `_forever`, which
        shows it and backs off; no pairing yet is checked again every minute."""
        if self._channel is not None:
            return None
        try:
            opened = await self._parts.blocking(self._build_channel)
        except Exception as exc:
            self.channel_state = ChannelState.FAILED
            self._channel_failure = (
                exc.category.value if isinstance(exc, PaError) else type(exc).__name__
            )
            raise
        configured = True
        if opened is None:
            configured = await self._parts.blocking(self._telegram_configured)
        self._channel_opened(opened, configured)
        if self._channel is None:
            return CHANNEL_OPEN_RETRY_S
        # Whatever waited for the channel says so no more.
        self.health.clear("prepare")
        self._start_channel_tasks(_need(self._tg))
        return None

    def _start_channel_tasks(self, tg: TaskGroup) -> None:
        if self._channel_tasks_started:
            return
        self._channel_tasks_started = True
        tg.start_soon(self._forever, "outbox", self._outbox_step)
        if self._briefing is not None:
            tg.start_soon(self._forever, "briefing", self._briefing_step)
        if self._prepare is not None:
            tg.start_soon(self._forever, "prepare", self._prepare_step)
        if self._ask is not None:
            if self._ask.owner_facts:
                tg.start_soon(self._forever, "owner_facts", self._facts_step)
            if self._ask.action_workflows is not None:
                tg.start_soon(self._forever, "action_workflows", self._action_workflow_step)
            if self._ask.skill_undos is not None:
                tg.start_soon(self._forever, "skill_learner", self._skill_learner_step)
                tg.start_soon(self._forever, "skill_work", self._skill_work_step)
                tg.start_soon(self._forever, "workflow_offers", self._workflow_offer_step)
        if self.browser_sites is not None:
            tg.start_soon(self._forever, "site_notices", self._site_notice_step)
        tg.start_soon(self._forever, "owner_channel", self._poller_step)
        tg.start_soon(self._forever, "channel_probe", self._probe_step)

    async def _site_notice_step(self) -> float:
        """Tell the owner once when a watched site signed them out (AD-42): "Sign in to <name>
        again". The intent key makes a restart or a second pass a no-op; the site is marked told
        only when the notice was handed to the channel."""
        watched, channel = self.browser_sites, self._channel
        if watched is None or channel is None:
            return SITE_NOTICE_CHECK_S
        ctx, adapter, store = self._ctx, channel.adapter, self.store

        def tell() -> None:
            for site in watched.unnotified_sign_outs(ctx):
                if send_hold(adapter) is not None:
                    return
                now = self._clock.now()
                payload = notify_owner_payload(
                    ctx.owner_id,
                    target=adapter.chat_id,
                    text=SIGN_IN_AGAIN.format(name=site.name),
                )
                last = "" if site.last_read_at is None else site.last_read_at.isoformat()
                proposed = ActionService(store).propose(
                    ctx,
                    payload,
                    intent_key=stable_key("site_signed_out", site.site_id, last),
                    now=now,
                    target_connection_id=ConnectionId(adapter.connection_id),
                )
                if proposed.state is ActionState.READY:
                    sent = Outbox(store).dispatch(ctx, proposed.proposal.action_id, adapter, now)
                    if sent.outcome is DispatchOutcome.KNOWN_NOT_SENT:
                        continue
                watched.mark_notified(ctx, site.site_id)

        await self._parts.blocking(tell)
        self.health.ok("site_notices")
        return SITE_NOTICE_CHECK_S

    async def _probe_step(self) -> float:
        """Ask a held channel whether it is back (`getMe`), in a worker thread, on its own task so
        a stalled or failing reconciler cannot starve it. A failure is logged by class only and
        the next tick probes again; no send is made and no attempt spent."""
        channel = self._channel
        if channel is None or not isinstance(channel.adapter, ChannelProbe):
            return PROBE_IDLE_S
        if send_hold(channel.adapter) is None:
            return PROBE_IDLE_S  # nothing held: an idle supervisor need not wake every tick
        try:
            await self._parts.blocking(channel.adapter.probe_if_due)
        except Exception as exc:
            _LOG.warning("channel probe failed (%s)", type(exc).__name__)
        return float(self._settings.run_outbox_tick_s)

    async def _reopen_channel(self) -> bool:
        """After a rejected token: read the keyring and build the channel again, so a token the
        owner fixed works without a restart.

        The old channel is not closed here: a step that took its adapter before the swap (the
        outbox, an answer being sent) may still be sending through it, and closing its client
        would turn that send `unknown`. It stays in `_owned_channels` and is closed with the
        supervisor; only when more than `RETIRED_CHANNELS_KEPT` have piled up (a token that stays
        wrong for days) are the oldest, retired long ago, closed."""
        try:
            opened = await self._parts.blocking(self._build_channel)
        except Exception as exc:
            self.health.fail("owner_channel", "stopped: " + _detail(exc))
            return False
        if opened is None:
            self.health.fail("owner_channel", "stopped: not paired")
            return False
        old = self._channel
        self._channel = opened
        self._bind_language(opened)
        self._bind_voice(opened)
        self._bind_stop(opened)
        if old is not None and opened.adapter is old.adapter:
            # The very same adapter came back (the keyring was read again): it still carries the
            # stop that the rejected token set, and nothing else would end it.
            release = getattr(opened.adapter, "clear_stopped", None)
            if callable(release):
                release()
        if opened is not old:
            self._owned_channels.append(opened)
            self._bind_language(opened)
            while len(self._owned_channels) > 1 + RETIRED_CHANNELS_KEPT:
                self._owned_channels.pop(0).close()
            if old is not None and not self._same_chat(old, opened):
                # Not a token that was fixed but another pairing: say so, with no ID.
                _LOG.warning("the owner channel was reopened for a different paired chat")
                log_activity("run", "channel_rebound")
                # An answer held for the old chat must never reach the new one.
                for _held in list(self._undelivered.values()):
                    await self._parts.blocking(
                        partial(discard_held_answer, self._ctx, self.store, self._clock, _held[0])
                    )
                self._undelivered.clear()
        # Every cache that holds the old adapter is built again from the new one: the chat agent
        # (its tools send through the adapter) and the confirmation cards.
        self._chat_agents.clear()
        self._confirmations = None
        self._confirmations_adapter = None
        self._prepared = False
        self._poll_stopped = False
        return True

    @staticmethod
    def _same_chat(old: OwnerChannelPort, new: OwnerChannelPort) -> bool:
        return (old.adapter.connection_id, old.adapter.chat_id) == (
            new.adapter.connection_id,
            new.adapter.chat_id,
        )

    def language_for(self, turn: Turn) -> str | None:
        """The transport language of a stored question: the channel's map for a Telegram turn,
        the API map (noted by the app server) for an app or terminal turn. It picks fixed lines
        and the pack's language line, never identity, policy or what the model may do."""
        if turn.interface in (OwnerInterface.APP, OwnerInterface.TERMINAL):
            return self._api_languages.lookup(turn.provider_message_id or "")
        return self._telegram_language(turn)

    def _bind_language(self, channel: OwnerChannelPort) -> None:
        """Code-written fallback text follows the language the transport reported for the
        question (Telegram's `language_code`, kept in memory by message ID)."""
        if isinstance(channel, LanguagePort):
            lookup = channel.languages.lookup
            self._telegram_language = lambda turn: lookup(turn.provider_message_id or "")
        else:
            self._telegram_language = lambda turn: None

    def _bind_research(self, store: Store) -> None:
        """Build the flight research over this process's store and cache. It holds no embedder:
        the research runs outside the model lock and a query embedding is a GPU job, so its
        workflow memory and cache are keyword-only (the family and site words are always in the
        query, so the right workflow is still nominated). The owner's approved workflows are
        indexed again by the first prepare pass (`_sync_research_index`, off the event loop)."""
        setup = None if self._prepare is None else self._prepare.research
        if setup is None:
            return
        workflows = WorkflowStore(store, self._clock)
        self._research = setup.build(
            ResearchServices(
                store=store,
                clock=self._clock,
                workflows=workflows,
                memory=self.workflow_memory(workflows, dense=False),
                observations=self.observation_cache(dense=False),
                blocking=self._parts.blocking,
            )
        )

    def _sync_research_index(self) -> None:
        """Index the owner's approved workflows again (a forget erases the workflow index; the
        workflows stay in the store, so this is how the replay rung finds them after one).
        Blocking; a fault is logged by class and never stops the step."""
        if self._research is None:
            return
        try:
            self._research.sync_workflow_index(self._ctx)
        except Exception as exc:
            kind = exc.category.value if isinstance(exc, PaError) else type(exc).__name__
            _LOG.warning("the workflow index was not rebuilt (%s)", kind)

    # --- serve and stop ---------------------------------------------------------------------

    async def _serve(self) -> None:
        async with anyio.create_task_group() as tg:
            self._tg = tg
            airport = self._settings.home_airport_problem
            if airport is not None:
                self.health.note("settings", f"{airport}; run john onboard travel")
            tg.start_soon(self._forever, "sync", self._discover_step)
            if self._triage is not None:
                tg.start_soon(self._forever, "triage", self._triage_step)
            else:
                self.health.note("triage", "not configured")
            if self._index is not None:
                tg.start_soon(self._forever, "index", self._index_step)
            if self._retention is not None:
                if self._triage is not None and self._retention.digest_providers:
                    tg.start_soon(self._forever, "digest", self._digest_step)
                tg.start_soon(self._forever, "retention", self._retention_step)
            if self._ask is not None and not self._ask_started:
                # Not tied to the channel: an app or terminal question is answered without one
                # (AD-38 R7); a Telegram question waits for it.
                self._ask_started = True
                tg.start_soon(self._forever, "ask", self._ask_step)
            if self._channel is not None:
                self._start_channel_tasks(tg)
            elif self._parts.owner_channel is not None:
                # No channel yet (no pairing, or a start that failed): look again while serving.
                tg.start_soon(self._forever, "owner_channel", self._open_channel_step)
                if self._prepare is not None:
                    self.health.note("prepare", "waiting for the owner channel")
            if self._honing is not None:
                # Not tied to the channel either: a candidate is stored without one and announced
                # by the first pass after it opens.
                tg.start_soon(self._forever, "honing", self._honing_step)
                tg.start_soon(self._forever, "curator", self._curator_step)
            # Not tied to the channel: sync batches and observations grow with or without one.
            tg.start_soon(self._forever, "prune", self._prune_step)
            if self._web is not None:
                tg.start_soon(self._forever, "web", self._web_step)
            tg.start_soon(self._forever, "backup", self._backup_step)
            tg.start_soon(self._forever, "heartbeat", self._heartbeat_step)
            self._start_app(tg)
            self.started.set()
            line = self._announcement()
            if line is not None and self._announce is not None:
                self._announce(line)
            try:
                await self._stop.wait()
            finally:
                # Shielded: a cancelled main task (Ctrl-C) still gets its grace period.
                with anyio.CancelScope(shield=True):
                    await self._drain()
                tg.cancel_scope.cancel()

    # --- the app (AD-36) --------------------------------------------------------------------

    def _start_app(self, tg: TaskGroup) -> None:
        """The John AI app on 127.0.0.1, in this process, beside the other loops. Optional: a
        taken port or a dead server is a health line and never stops the supervisor."""
        if not self._settings.app_enabled:
            self.health.note("app", "off (PA_APP_ENABLED=false)")
            return
        tg.start_soon(self._app_server)

    def _app_report(self, detail: str | None) -> None:
        if detail is None:
            self.health.clear("app")
            log_activity("app", "listening")
            self._record_listening()
        else:
            self.health.note("app", detail)
            log_activity("app", "not_listening")

    def _app_minimal(self) -> bool:
        """The minimal-replies setting, read on every request: a change needs no restart."""
        from pa.channel.telegram import TelegramEnvironment, minimal_replies_setting

        return minimal_replies_setting(
            TelegramEnvironment(data_dir=self._settings.data_dir, mode=self._settings.mode)
        )

    def _record_listening(self) -> None:
        from pa.appserver.server import write_listening

        try:
            write_listening(
                self._settings.data_dir,
                self._settings.app_port,
                self._clock.now(),
                lan_address=self._lan_address,
            )
        except OSError:
            _LOG.warning("the app's listening file could not be written")

    def _lan_address_changed(self, address: str | None) -> None:
        """Rewrite `listening.json` with the phone listener's address, only once the app itself
        has written it (bound) and never after it was removed at stop."""
        from pa.appserver.server import listening_file

        self._lan_address = address
        if listening_file(self._settings.data_dir).exists():
            self._record_listening()

    async def _app_server(self) -> None:
        from pa.appserver.server import listening_file, serve_app

        s = self._settings
        try:
            app = self._build_app()
        except Exception as exc:  # the app is optional: a faulty setup never stops john run
            _LOG.warning("the app could not be set up (%s)", type(exc).__name__)
            self.health.note("app", "could not start")
            return
        marker = listening_file(s.data_dir)
        lan, devices = self._lan
        try:
            marker.unlink(missing_ok=True)  # a file from a run that died names nobody
            async with anyio.create_task_group() as tg:
                if lan is not None and devices is not None:
                    if len(devices) > 0:
                        # A phone is paired: listen for it from the start, but only on a
                        # network one paired on (AD-39), so a café Wi-Fi gets no listener.
                        lan.open(allowed=devices.networks())
                    tg.start_soon(lan.run, app, self._stop)
                remote = self._remote
                if remote is not None:
                    tg.start_soon(remote.listener.run, app, self._stop)
                    await anyio.to_thread.run_sync(remote.restore)  # left on: listen again
                await serve_app(
                    app,
                    port=s.app_port,
                    shutdown_grace_s=s.run_shutdown_grace_s,
                    stop=self._stop,
                    report=self._app_report,
                )
                tg.cancel_scope.cancel()  # no loopback app: no phone listener either
        finally:
            with contextlib.suppress(OSError):
                marker.unlink(missing_ok=True)

    def chat_deps(self) -> ChatDeps | None:
        """What the app server's chat routes need, from this supervisor (None without an ask
        path, so the routes answer `no_ask`). The owner is the supervisor's, with the terminal's
        context (the app acts as `cli`); the cap and the queue numbers are the ask step's own."""
        from pa.appserver.chat import ChatDeps

        ask = self._ask
        commands = self.command_runner()
        if ask is None and commands is None:
            return None
        s = self._settings
        # Commands need neither a paired Telegram channel nor a model (AD-38 H1c): without an ask
        # path the routes still run them, and a question answers `no_ask`.
        return ChatDeps(
            log=ask.log if ask is not None else ConversationLog(self.store, self._clock),
            store=self.store,
            ctx=issue_trusted_context(self._owner, TrustedChannel.CLI, s.mode),
            clock=self._clock,
            connection=self.interface_connection,
            recovering=self.store.recovery.is_recovering,
            wake=self.wake_ask,
            note_language=self._api_languages.note,
            minimal=self._app_minimal,
            per_hour=s.ask_rate_per_hour,
            cap_window=ASK_WINDOW,
            queue_window=EXPIRED_REPLY_WINDOW,
            stale_after=ask.stale_after if ask is not None else ASK_STALE_AFTER,
            expired_after=EXPIRED_REPLY_WINDOW,
            ask_wired=ask is not None,
            commands=commands,
            activity=self._activity,
        )

    def _stop_active(self) -> bool:
        """`/stop`: ask the running turn to end at its next model call. True when one was running
        (a second `/stop` while it ends says so again); the flag dies with the turn's budget."""
        active = self._active
        if active is None:
            return False
        # Set even while writing: an output check can still retry with another model call.
        active[1].stop_requested = True
        return True

    def _activity(self, turn_id: str) -> dict[str, object] | None:
        """The activity line of the turn being answered, from its in-memory budget; None for any
        other turn (the route says `waiting`). Closed values only: enums, integers, a time."""
        active = self._active
        if active is None or active[0] != turn_id:
            return None
        budget = active[1]
        episode = budget.episode
        return {
            "stage": "waiting" if budget.stage is None else budget.stage.value,
            "tool": None if budget.family is None else budget.family.value,
            "calls_used": episode.calls_used,
            "calls_cap": episode.max_calls,
            "seconds": round(episode.active_ms_used / 1000, 1),
            "since": budget.since,
        }

    def command_runner(self) -> CommandRunner | None:
        """The process's one command runner, over the desk's own sites, tools and held commands
        (None without a desk). It is the only way a command line of the app or the terminal API
        runs, and the desk's applier for a held command."""
        desk = self._desk
        if desk is None:
            return None
        if self._command_runner is None:
            ask = self._ask

            def connection() -> ConnectionId | None:
                found = self.interface_connection()
                return found.connection_id if found.state.value == "ok" else None

            self._command_runner = CommandRunner(
                self.store,
                self._owner,
                self._clock,
                self._settings.mode,
                desk=desk,
                conversation=(
                    None
                    if ask is None
                    else ConversationCommands(ask.log, ask.profile, self._stop_active)
                ),
                connection=connection,
                owner_entity=lambda: None if ask is None else ask.profile.owner_entity,
                workflows=None if ask is None else ask.awf_commands,
            )
        return self._command_runner

    def confirm_deps(self, chat: ChatDeps | None) -> ConfirmDeps | None:
        """What the app server's confirmation routes need (None without a desk, so the routes
        answer `no_confirmations`). The code store and the answered records live as long as the
        app server; the desk tells the store which subjects left, so their codes go too. The
        `POST` budget is the chat routes' own, so a session has one."""
        from pa.appserver.chat import SessionRates
        from pa.appserver.codes import AnsweredRecords, AppCodes
        from pa.appserver.confirm import ConfirmDeps

        desk = self._desk
        if desk is None:
            return None
        codes = AppCodes(self._clock)
        desk.add_listener(codes.purge_subjects)
        return ConfirmDeps(
            desk=desk,
            ctx=issue_trusted_context(self._owner, TrustedChannel.CLI, self._settings.mode),
            clock=self._clock,
            codes=codes,
            answered=AnsweredRecords(self._clock),
            rates=SessionRates() if chat is None else chat.rates,
        )

    def approval_deps(self, confirm: ConfirmDeps | None) -> ApprovalDeps | None:
        """What the app server's approval routes need: the confirmation routes' own code store,
        answered records and `POST` budget (so a decision in either family purges the other's
        codes and a session has one budget), and the approval service over the same store. None
        without a confirmation setup, so the routes answer `no_confirmations`."""
        from pa.actions.approvals import ApprovalService
        from pa.appserver.approve import ApprovalDeps
        from pa.channel.interface_approvals import InterfaceApprovals

        if confirm is None:
            return None
        return ApprovalDeps(
            approvals=InterfaceApprovals(self.store),
            service=ApprovalService(self.store),
            ctx=confirm.ctx,
            clock=self._clock,
            codes=confirm.codes,
            answered=confirm.answered,
            rates=confirm.rates,
        )

    def _build_app(self) -> Any:
        # Imported here: the app's views pull in the terminal's view models, which the other loops
        # do not need, and a module-level import would make a cycle through `pa.cli`.
        from pa.agents.roles import ROLE_CARDS
        from pa.appserver.auth import LoginCodes, Sessions
        from pa.appserver.devices import Devices, MemorySecrets, devices_file
        from pa.appserver.discovery import Announcer
        from pa.appserver.files import login_file, terminal_login_file
        from pa.appserver.remote import RemoteControl, remote_state_file
        from pa.appserver.server import LanListener, RemoteListener, create_app
        from pa.appserver.views import ViewDeps
        from pa.ops.run_status import read_run_view

        s = self._settings
        chat = self.chat_deps()
        confirm = self.confirm_deps(chat)
        hosted_key: bool | None = None
        # Paired phones (AD-39): their keys in the same secret store as every other secret, in
        # memory in fixture mode. No store (a platform without the Credential Manager): the app
        # runs and no phone can pair.
        secrets = self._parts.secrets
        if secrets is None and s.mode is RuntimeMode.FIXTURE:
            secrets = SecretStore(MemorySecrets())
        if secrets is None:
            try:
                secrets = open_windows_secret_store()
            except PaError:
                secrets = None
        if s.model_provider is ModelProvider.ANTHROPIC:
            hosted_key = stored_hosted_key(secrets)  # once, here: the idle poll never reads it
        deps = ViewDeps(
            store=self.store,
            ctx=issue_trusted_context(self._owner, TrustedChannel.CLI, s.mode),
            clock=self._clock,
            settings=s,
            db_path=self._db_path,
            runtime=lambda: read_run_view(self._db_path),
            minimal=self._app_minimal,
            roles={card.prompt_version: card.role.value for card in ROLE_CARDS.values()},
            hosted_key=hosted_key,
        )
        devices = None
        lan = None
        if secrets is not None:
            devices = Devices(devices_file(s.data_dir), secrets, self._clock)
            lan = LanListener(
                port=s.app_port,
                clock=self._clock,
                shutdown_grace_s=s.run_shutdown_grace_s,
                report=self._lan_report,
                stopped=lambda: self._lan_address_changed(None),
                # Fixture runs never multicast.
                announcer=None if s.mode is RuntimeMode.FIXTURE else Announcer(),
            )
        self._lan = (lan, devices)
        remote_port = s.app_remote_port or s.app_port + 1
        if devices is not None and remote_port != s.app_port and remote_port <= 65535:
            self._remote = RemoteControl(
                listener=RemoteListener(
                    port=remote_port, clock=self._clock, shutdown_grace_s=s.run_shutdown_grace_s
                ),
                clock=self._clock,
                state_file=remote_state_file(s.data_dir),
                run=system_runner,
            )
        if self.app_sessions is None:
            self.app_sessions = Sessions(self._clock)
        return create_app(
            setup=self._setup_deps(secrets),
            deps=deps,
            logins=LoginCodes(login_file(s.data_dir), self._clock),
            terminal_logins=LoginCodes(terminal_login_file(s.data_dir), self._clock),
            sessions=self.app_sessions,
            port=s.app_port,
            ready=lambda: not self._stopping,
            chat=chat,
            confirm=confirm,
            approve=self.approval_deps(confirm),
            devices=devices,
            lan=lan,
            remote=self._remote,
        )

    def _setup_deps(self, secrets: SecretStore | None) -> SetupDeps:
        """The app's desktop-only setup routes (AD-40): the CLI's service functions over this
        supervisor's store, secret store and confirmation desk."""
        from pa.appserver.setup import setup_deps
        from pa.appserver.setup_browser import BrowserSetup
        from pa.ops.app_setup import AppSetup
        from pa.ops.paths import default_env_path

        s = self._settings
        ctx = issue_trusted_context(self._owner, TrustedChannel.CLI, s.mode)
        ports = AppSetup(
            settings=s,
            store=self.store,
            ctx=ctx,
            clock=self._clock,
            secrets=secrets,
            env_path=default_env_path(),
            db_path=self._db_path,
            desk=self._desk,
            restarter=self.request_restart,
        )
        watched = self.browser_sites
        browser = None if watched is None else BrowserSetup(watched, ctx)
        deps = setup_deps(ports, self._clock, browser)
        self._setup_jobs = deps.jobs
        return deps

    def _lan_report(self, detail: str | None) -> None:
        lan = self._lan[0]
        self._lan_address_changed(lan.address if detail is None and lan is not None else None)
        if detail is None:
            self.health.clear("app_lan")
        else:
            self.health.note("app_lan", f"phone listener: {detail}")

    async def _heartbeat_step(self) -> float:
        self.health.touch()
        desk = self._desk
        if desk is not None:
            # Held text of an erased chat leaves memory within one beat, even when no one reads
            # the app. A worker thread: the sweep reads the store, never the event loop.
            try:
                await self._parts.blocking(lambda: desk.sweep(self._ask_ctx, self._clock.now()))
            except Exception as exc:  # a failed sweep is retried next beat and never fails the beat
                _LOG.warning("the held-changes sweep failed (%s)", type(exc).__name__)
        return HEARTBEAT_S

    async def _drain(self) -> None:
        self._stopping = True
        grace = self._settings.run_shutdown_grace_s
        deadline = anyio.current_time() + grace
        with anyio.move_on_after(grace) as scope:
            await self._idle.wait()
        if scope.cancelled_caught:
            _LOG.warning("shutdown grace expired with work in flight; it is cancelled")
        jobs = self._setup_jobs
        if jobs is not None and jobs.running():
            # The same grace, not a second one: the store closes after this.
            left = max(0.0, deadline - anyio.current_time())
            if not await self._parts.blocking(partial(jobs.wait, left)):
                _LOG.warning("shutdown grace expired with a setup job running; it is cut off")

    @contextmanager
    def _work(self) -> Iterator[None]:
        """Marks the span in which a task does work (not sleeping): a stop waits for these."""
        if self._busy == 0:
            self._idle = anyio.Event()
        self._busy += 1
        try:
            yield
        finally:
            self._busy -= 1
            if self._busy == 0:
                self._idle.set()

    async def _sleep(self, seconds: float) -> None:
        await self._parts.sleep(seconds)

    async def _forever(self, name: str, step: Callable[[], Awaitable[float | None]]) -> None:
        """Run `step` until it returns None (the task is over) or the supervisor stops. A step
        returns the seconds to sleep. Any failure is logged without content, shown in the
        health lines and retried with exponential backoff; only cancellation ends the task."""
        failures = 0
        while not self._stopping:
            try:
                delay = await step()
                failures = 0
            except Exception as exc:  # cancellation is a BaseException and passes through
                failures += 1
                _LOG.warning("%s failed (%s)", name, type(exc).__name__)
                if name == "owner_channel" and failures == 1:
                    self._log_channel_failing()
                self.health.fail(name, _detail(exc))
                delay = _backoff(failures)
            if delay is None:
                return
            await self._sleep(delay)

    # --- sync -------------------------------------------------------------------------------

    async def _discover_step(self) -> float:
        """Start a task for every active connection that has an adapter and none yet."""
        store, ctx = self.store, self._ctx
        with store.db.reader() as conn:
            rows = conn.execute(
                "SELECT connection_id FROM connections WHERE owner_id = ? AND state = ?"
                " ORDER BY connection_id",
                (ctx.owner_id, ConnectionState.ACTIVE.value),
            ).fetchall()
        for row in rows:
            connection_id = ConnectionId(row["connection_id"])
            if connection_id in self._sync_tasks:
                continue
            connection = store.connections.get_connection(ctx, connection_id)
            if connection is None or connection.state is not ConnectionState.ACTIVE:
                continue
            if is_non_sync_provider(connection.provider):
                continue
            label = self._label(connection_id, connection.provider)
            name = f"sync:{label}"
            try:
                adapter = self._parts.registry.build(connection)
            except PaError as exc:
                self.health.fail(name, exc.category.value)
                continue
            if adapter is None:
                self.health.note(
                    name,
                    f"not ready: no adapter for {connection.provider} yet (consent, chats, bridge)",
                )
                continue
            self.health.clear(name)
            self._sync_tasks.add(connection_id)
            _need(self._tg).start_soon(
                self._sync_task, connection_id, connection.provider, adapter, label
            )
        self.health.ok("sync")  # a transient discovery failure clears once one pass succeeds
        return DISCOVER_INTERVAL_S

    def _label(self, connection_id: ConnectionId, provider: str) -> str:
        known = self._labels.get(connection_id)
        if known is None:
            self._ordinals[provider] = self._ordinals.get(provider, 0) + 1
            known = self._labels[connection_id] = f"{provider}:{self._ordinals[provider]}"
        return known

    def _start_floor(
        self, connection_id: ConnectionId, provider: str, adapter: SourceAdapter
    ) -> datetime | None:
        """The earliest first run of a (re)started task: a seeded jitter so connections do not
        all hit their providers together, and the persisted last attempt plus its interval, so a
        flapping restart loop does not call a provider each time. A failing connection is held
        by its stored `next_due_at`; a batch left staging resumes after the short retry delay."""
        now = self._clock.now()
        retry = timedelta(seconds=self._settings.run_retry_delay_s)
        floor: datetime | None = None
        jitter = self._settings.run_start_jitter_s
        if jitter > 0:
            floor = now + timedelta(seconds=self._rng.uniform(0, jitter))
        try:
            fingerprint = adapter.query_fingerprint()
            state = self._read_sync_state(connection_id, fingerprint)
            if state is None or not state.last_attempt_at or state.consecutive_failures:
                return floor
            gap = (
                retry
                if self._batch_open(connection_id, fingerprint)
                else self._parts.registry.interval(provider)
            )
            # Clamped: a stamp in the future (a clock that jumped back, a damaged row) delays
            # the first run by one interval at most, never until the stamp.
            persisted = min(state.last_attempt_at + gap, now + gap)
        except Exception as exc:  # an unusable stamp (overflow, bad date) must not end pa run
            _LOG.warning("the persisted sync stamp is unusable (%s)", type(exc).__name__)
            persisted = now + retry
        return persisted if floor is None else max(floor, persisted)

    def _read_sync_state(
        self, connection_id: ConnectionId, fingerprint: str
    ) -> SourceSyncState | None:
        """The stored sync state, or None when the row cannot be read (a damaged stamp). The
        run that follows then rewrites it, and the runtime's own floor keeps the schedule."""
        try:
            return self.store.sync.get_sync_state(self._ctx, connection_id, fingerprint)
        except Exception as exc:
            _LOG.warning("the stored sync state is unreadable (%s)", type(exc).__name__)
            return None

    async def _sync_task(
        self, connection_id: ConnectionId, provider: str, adapter: SourceAdapter, label: str
    ) -> None:
        task = _SyncTask()
        name = f"sync:{label}"
        try:
            task.not_before = self._start_floor(connection_id, provider, adapter)
            await self._forever(
                name, lambda: self._sync_step(connection_id, provider, adapter, task, name)
            )
        finally:
            self._sync_tasks.discard(connection_id)

    async def _sync_step(
        self,
        connection_id: ConnectionId,
        provider: str,
        adapter: SourceAdapter,
        task: _SyncTask,
        name: str,
    ) -> float | None:
        store, ctx = self.store, self._ctx
        # Re-read before every run: a pause, revoke or forget ends the task here.
        connection = store.connections.get_connection(ctx, connection_id)
        if connection is None or connection.state is not ConnectionState.ACTIVE:
            self.health.clear(name)
            return None
        fingerprint = adapter.query_fingerprint()
        state = self._read_sync_state(connection_id, fingerprint)
        floors = [t for t in (None if state is None else state.next_due_at, task.not_before) if t]
        now = self._clock.now()
        if floors and max(floors) > now:
            return min((max(floors) - now).total_seconds(), MAX_SLEEP_S)
        if self._stopping:
            return None
        # At most `run_sync_concurrency` slices run at once across connections.
        async with self._sync_slots:
            return await self._sync_run(connection_id, provider, adapter, task, name, fingerprint)

    async def _sync_run(
        self,
        connection_id: ConnectionId,
        provider: str,
        adapter: SourceAdapter,
        task: _SyncTask,
        name: str,
        fingerprint: str,
    ) -> float | None:
        ctx = self._ctx
        now = self._clock.now()
        interval = self._parts.registry.interval(provider)
        retry = timedelta(seconds=self._settings.run_retry_delay_s)
        runner = _need(self._runner)
        with self._work():
            try:
                receipt = await runner.run_once(ctx, adapter, connection_id, now)
            except CredentialMismatch:
                # The stored credential is another account's: nothing was fetched and no cursor
                # moved. Say so without detail and wait a full interval before looking again.
                task.not_before = now + interval
                self.health.note(
                    name, "not ready: the stored credential is not this connection's account"
                )
                return 0.0
            except PaError as exc:
                # The Google clients' messages are fixed text ("gmail api answered HTTP 503");
                # shown only for those providers and only if they pass the plain-sentence check.
                self._note_failed_run(
                    connection_id,
                    fingerprint,
                    task,
                    now,
                    retry,
                    exc.category,
                    name,
                    detail=_detail(exc, message=provider in _FIXED_TEXT_PROVIDERS),
                    limited=exc if isinstance(exc, RateLimited) else None,
                )
                return 0.0
            except Exception as exc:  # the runner types adapter failures; this is a store fault
                _LOG.warning("%s run failed (%s)", name, type(exc).__name__)
                self._note_failed_run(
                    connection_id,
                    fingerprint,
                    task,
                    now,
                    retry,
                    ErrorCategory.SOURCE_UNAVAILABLE,
                    name,
                    record=True,
                    detail=type(exc).__name__,
                )
                return 0.0
        self.health.ok(name)
        task.stale = 0
        self._log_sync(task, provider, receipt)
        if receipt is not None:
            task.resumes = 0
            task.not_before = now + interval
            self.wake_model_work()  # new events: triage looks now, not at its next idle look
        elif self._batch_open(connection_id, fingerprint) and task.resumes < RESUME_STREAK_LIMIT:
            # Progress: the slice ended with pages left. Resume soon, but not without bound.
            task.resumes += 1
            task.not_before = now + retry
        else:
            # A success that published nothing (an expired cursor, an endless empty page) waits
            # the base interval, so it can never run faster than that.
            task.resumes = 0
            task.not_before = now + interval
        return 0.0

    @staticmethod
    def _log_sync(task: _SyncTask, provider: str, receipt: PublishReceipt | None) -> None:
        """One content-free line per outcome change: new items always, "no changes" once until
        something else happens, so a quiet source does not fill the log every interval."""
        arrived = 0 if receipt is None else receipt.events_new
        if arrived:
            log_activity("sync", "synced", count=arrived, source=provider)
            task.logged = "synced"
        elif task.logged != "no_changes":
            log_activity("sync", "no_changes", source=provider)
            task.logged = "no_changes"

    def _note_failed_run(
        self,
        connection_id: ConnectionId,
        fingerprint: str,
        task: _SyncTask,
        now: datetime,
        retry: timedelta,
        category: ErrorCategory,
        name: str,
        *,
        record: bool = False,
        detail: str | None = None,
        limited: RateLimited | None = None,
    ) -> None:
        # Whatever the category, wait at least the retry delay: if recording the failure fails
        # too, the stored backoff is missing and this floor is all that prevents a hot loop.
        task.not_before = now + retry
        if category is ErrorCategory.STALE_REVISION:
            task.stale += 1
            if task.stale >= STALE_FAILURE_LIMIT:
                record = True  # a persistent lost race is a failure for backoff
        else:
            task.stale = 0
        if record:
            try:
                self.store.sync.record_sync_failure(
                    self._ctx,
                    connection_id,
                    fingerprint,
                    now,
                    category,
                    self._rng,
                )
            except Exception:  # health bookkeeping must not end the task
                _LOG.warning("could not record the sync failure")
        if not self.health.failing(name):  # the first failure of a streak, not every retry
            code = {
                ErrorCategory.RATE_LIMITED: "rate_limited",
                ErrorCategory.SOURCE_UNAVAILABLE: "source_unavailable",
            }.get(category)
            provider = name.removeprefix("sync:").partition(":")[0]
            if code is None:
                log_activity("sync", "failed", source=provider)
            else:
                log_activity("run", code, source=provider)
            task.logged = "failed"
        if limited is not None:
            # Every attempt, not only the first of a streak: which call, which Google reason,
            # whether Retry-After came and how many pauses it took. All fixed-shape tokens.
            provider = name.removeprefix("sync:").partition(":")[0]
            why = limited.reason or "none"
            header = "retry_after" if limited.retry_after_present else "no_retry_after"
            log_activity(
                "run",
                "rate_limit_why",
                ref=f"why_{why}.{header}" + (f".{limited.call}" if limited.call else ""),
                count=limited.backoffs,
                source=provider,
            )
        self.health.fail(name, detail if detail is not None else category.value)

    def _batch_open(self, connection_id: ConnectionId, fingerprint: str) -> bool:
        with self.store.db.reader() as conn:
            row = conn.execute(
                "SELECT 1 FROM sync_batches WHERE owner_id = ? AND connection_id = ?"
                " AND query_fingerprint = ? AND state IN ('staging', 'complete') LIMIT 1",
                (self._ctx.owner_id, connection_id, fingerprint),
            ).fetchone()
        return row is not None

    # --- the hosted model that is not taking calls (D1.7e) ----------------------------------

    def _hold_for_model(self, name: str, model: Model | None) -> float | None:
        """Seconds to wait before looking again when the hosted model is not taking calls, else
        `None`. Asked before a pass leases anything, so a closed door (budget, cap, pause, key,
        credit, usage file) neither fails nor spends an attempt on any window. The health line
        names the reason code; it is a note, not a failure, and the pass that finds the model open
        again clears it. Nothing is sent to ask."""
        try:
            wait = None if model is None else model_wait(model)
        except PaError as exc:
            # The hosted model cannot be built at all (a Claude model the class does not run).
            # Nothing is leased, and the status says what it is: a setting to fix, not a wait.
            self.health.fail(name, f"the Claude API model cannot be used: {exc.category.value}")
            self.health.set_model("unavailable")
            return TRIAGE_UNAVAILABLE_WAIT_S
        if wait is None:
            return None
        detail = f"waiting for the Claude API: {wait.reason.value}"
        if self._waiting.get(name) != wait.reason:
            self._waiting[name] = wait.reason
            log_activity("run", "model_waiting")
        self.health.note(name, detail)
        self.health.set_model("unavailable")
        if wait.until is None:
            return TRIAGE_UNAVAILABLE_WAIT_S  # only the owner can end it: look again in a minute
        remaining = (wait.until - self._clock.now()).total_seconds()
        return min(max(remaining, 1.0), TRIAGE_FAILING_MAX_WAIT_S)

    def _model_open(self, name: str) -> None:
        """The pass found the model taking calls: forget that it waited."""
        self._waiting.pop(name, None)

    # --- triage -----------------------------------------------------------------------------

    async def _triage_step(self) -> float:
        deps = _need(self._triage)
        store, ctx = self.store, self._ctx
        idle = float(self._settings.run_triage_idle_s)
        # A fresh event before the look, so events published after the look still wake the wait.
        wake = self._triage_wake = anyio.Event()
        with self._work():
            now = self._clock.now()
            if not self._fit_requeued:
                self._fit_requeued = True
                requeued = requeue_unfitted_windows(ctx, store, now)
                if requeued:
                    log_activity("job", "requeued_fit", count=requeued)
                lost = requeue_lost_call_windows(ctx, store, now)
                if lost:
                    log_activity("job", "requeued_recovery", count=lost)
            # Idempotent: also covers a crash between a publication and its job creation.
            created = store.jobs.materialize_jobs(ctx, now)
            windows = WindowRepository(store.db)
            admitted = windows.process_event_jobs(
                ctx, store.jobs, EVENT_WORKER, now, TRIAGE_LEASE, WindowLimits()
            )
            if admitted:
                self._window_hold_until = now + _WINDOW_HOLD
            windows.close_due_windows(ctx, now, WindowLimits())
        # One job per lock hold, and a look for the owner's waiting question before each: a
        # backlog of hundreds of windows (a first mailbox read) would otherwise keep every
        # question behind it, since the lock is first come, first served. This is the only
        # triage caller, so the jobs still run one at a time.
        held = self._hold_for_model("triage", deps.model)
        if held is not None:
            # New events still wake this look: their windows are made and closed above, so they
            # wait as pending jobs and none is lost behind a long wait.
            await self._wait_for(wake, held)
            return 0.0
        self._model_open("triage")
        done: list[Job] = []
        unavailable = False
        model_failed = False
        waiting = False
        runs = RunRepository(store.db)
        while not self._stopping:
            # Asked before every lease, not once a pass: a cap or a budget reached part way
            # through a backlog must not cost the next window an attempt.
            if done and self._hold_for_model("triage", deps.model) is not None:
                waiting = True
                break
            await self._owner_first()
            async with self.model_lock:
                with self._work():
                    taken = await process_triage_jobs(
                        ctx,
                        store,
                        deps.model,
                        deps.linker,
                        deps.owner_handles,
                        self._clock,
                        TRIAGE_WORKER,
                        TRIAGE_LEASE,
                        limit=1,
                        chat_gate=deps.chat_gate,
                        undated_max_age=timedelta(days=self._settings.triage_undated_max_age_days),
                    )
            if not taken:
                break
            if taken[0].state is JobState.PENDING:
                # The local model refused the connection: the job went back behind a backoff and
                # the rest of the backlog would meet the same closed door.
                unavailable = True
                break
            done.extend(taken)
            # Logged as each job ends, not after the drain: a backlog of hundreds of windows
            # takes hours, and a stop or a fault before the end of the loop dropped every line
            # of the jobs already finished (the cut counts never reached the log).
            self._log_triage_end(runs, taken[0])
            if (
                taken[0].state is JobState.FAILED
                and runs.last_failure(ctx, taken[0].job_id) in _MODEL_FAULTS
            ):
                # The model answered with an error, dropped the call or timed out. That window
                # is spent, and the next ones would meet the same fault: stop the drain here
                # instead of failing the whole backlog in seconds, and say so in the status.
                unavailable = model_failed = True
                break
        answered = any(job.state is JobState.SUCCEEDED for job in done)
        if answered:
            self._triage_model_failures = 0
        if unavailable:
            if not self.health.failing("triage"):
                log_activity("run", "model_unavailable")
            self.health.fail("triage", "model unavailable")
            self.health.set_model("unavailable")
        elif not waiting:  # while it waits, the note that names the reason stands
            self.health.ok("triage")
            if answered:  # only a job that succeeded proves the model answered
                self.health.set_model("resident")
        remark = None if deps.note is None else deps.note()
        if remark is None:
            self.health.clear("owner_alias")
        else:
            self.health.note("owner_alias", remark)
        if done:
            self._prepare_wake.set()  # a triaged window may have made or changed a task
        if model_failed:
            self._triage_model_failures += 1
            doubled = TRIAGE_UNAVAILABLE_WAIT_S * 2 ** (self._triage_model_failures - 1)
            return min(doubled, TRIAGE_FAILING_MAX_WAIT_S)
        if unavailable:
            return TRIAGE_UNAVAILABLE_WAIT_S
        if created or admitted or done:
            self._triage_idle.busy()
            return 0.0
        hold = self._window_hold_until is not None and self._clock.now() < self._window_hold_until
        await self._wait_for(wake, self._triage_idle.idle(idle, hold=hold))
        return 0.0

    def _tidy_marker(self) -> Path:
        return self._db_path.with_name(self._db_path.name + TIDY_MARKER_SUFFIX)

    def _tidy_old_tasks(self, now: datetime) -> None:
        """The one-time tidy of tasks earlier versions made from old messages (D3.x). A marker
        file beside the database (the tidy has no table and no migration) is written only after
        a pass that finished without a fault and without hitting its batch limit; with the marker
        present a start does nothing, whatever the settings say now. A fault is logged by class
        and never stops the worker; the next start tries again."""
        marker = self._tidy_marker()
        if marker.exists():
            return
        try:
            report = tidy_stale_on_arrival(
                self.store,
                self._ctx,
                now,
                timedelta(days=self._settings.triage_undated_max_age_days),
            )
        except Exception as exc:
            _LOG.warning("old tasks not tidied (%s)", type(exc).__name__)
            return
        if report.cancelled:
            log_activity("tasks", "tidied_old", count=report.cancelled)
            self.health.note(TIDIED_NOTE, tidied_text(report.cancelled))
        if not report.complete:
            return
        temporary = marker.with_name(marker.name + ".partial")
        try:
            temporary.write_text("done\n", encoding="utf-8")
            temporary.replace(marker)
        except OSError:
            _LOG.warning("the old-task tidy marker could not be written")

    def _log_triage_end(self, runs: RunRepository, job: Job) -> None:
        """The content-free lines for one ended triage job: it finished or failed, and, for a
        completed run, how the window was read. A window that was shortened or read in part says
        so with counts only, never a message."""
        log_activity(
            "job", "finished" if job.state is JobState.SUCCEEDED else "failed", ref=job.job_id
        )
        stage = runs.last_stage(self._ctx, job.job_id)
        fit = parse_fit_stage(stage)
        if fit is not None and job.state is JobState.SUCCEEDED:
            cut, left_out = fit
            if left_out:
                log_activity("triage", "read_in_part", ref=job.job_id, count=left_out)
            if cut:
                log_activity("triage", "cut_messages", ref=job.job_id, count=cut)
        # A suggestion the staleness gate dropped leaves only its stage part; count it here so a
        # backlog read after downtime shows how many tasks were skipped as already over.
        skipped = sum(1 for part in (stage or "").split(";") if part.startswith(SKIPPED_PREFIX))
        if skipped and job.state is JobState.SUCCEEDED:
            log_activity("triage", "skipped_stale", ref=job.job_id, count=skipped)

    # --- digest and retention (D3.21) --------------------------------------------------------

    async def _digest_step(self) -> float:
        """Digest the oldest triaged chat window that has no digest yet: one model call under the
        model lock, after a look for the owner's waiting question like every other model job."""
        deps, retention = _need(self._triage), _need(self._retention)
        held = self._hold_for_model("digest", deps.model)
        if held is not None:
            return held
        self._model_open("digest")
        await self._owner_first()
        async with self.model_lock:
            with self._work():
                outcome = await digest_next_window(
                    self._ctx,
                    self.store,
                    deps.model,
                    self._clock,
                    deps.owner_handles,
                    retention.digest_providers,
                    chat_gate=deps.chat_gate,
                )
        if outcome is DigestOutcome.UNAVAILABLE:
            if not self.health.failing("digest"):
                log_activity("run", "model_unavailable")
            self.health.fail("digest", "model unavailable")
            self.health.set_model("unavailable")
            return TRIAGE_UNAVAILABLE_WAIT_S
        self.health.ok("digest")
        if outcome is not DigestOutcome.NONE:
            self.health.set_model("resident")
        if outcome is DigestOutcome.NONE:
            return DIGEST_IDLE_S
        return 0.0

    async def _retention_step(self) -> float:
        """Drop the text of messages that were processed (triage, digest and indexing finished)
        and are older than their provider's grace period, and blank the bridge's transit copy of
        the text the sync cursor already passed. Content-free: only a count is logged."""
        retention = _need(self._retention)
        now = self._clock.now()

        def run() -> int:
            excluded = {} if retention.excluded is None else retention.excluded()
            report = drop_processed_bodies(
                self.store, self._ctx, now, retention.rules, excluded=excluded
            )
            if retention.scrub_log is not None:
                token = self._whatsapp_cursor()
                if token is not None:
                    retention.scrub_log(token)
            return report.bodies

        with self._work():
            dropped = await self._parts.blocking(run)
        self.health.ok("retention")
        if dropped:
            log_activity("retention", "text_dropped", count=dropped)
        return RETENTION_INTERVAL_S

    def _whatsapp_cursor(self) -> int | None:
        """The lowest published position of the owner's WhatsApp connections: everything up to it
        is in the database, so the bridge's copy of that text is no longer needed."""
        with self.store.db.reader() as conn:
            rows = conn.execute(
                "SELECT c.token FROM source_cursors c JOIN connections k"
                " ON k.owner_id = c.owner_id AND k.connection_id = c.connection_id"
                " WHERE c.owner_id = ? AND k.provider = 'whatsapp' AND c.coverage = 'complete'",
                (self._ctx.owner_id,),
            ).fetchall()
        tokens = [
            int(r["token"]) for r in rows if r["token"] is not None and r["token"].isdecimal()
        ]
        return min(tokens) if tokens else None

    # --- preparation ------------------------------------------------------------------------

    async def _prepare_step(self) -> float:
        """Prepare the next step of one active obligation revision that has none (D6.7).

        At most one model-bound run per pass, under the model lock, with the episode budget
        (8 calls, 120 s) enforced by `NextStepService`. Nothing is re-prompted for a revision
        that was prepared or failed: see `pa.ops.prepare`. No transaction is open across the
        model call."""
        deps = _need(self._prepare)
        channel = _need(self._channel)
        idle = float(self._settings.run_triage_idle_s)
        wake = self._prepare_wake = anyio.Event()
        await self._owner_first()
        if self._research is not None and not self._research_indexed:
            await self._parts.blocking(self._sync_research_index)
            self._research_indexed = True
        held = self._hold_for_model("prepare", deps.model)
        if held is not None:
            self._prepare_waiting = True
            await self._wait_for(wake, held)  # a triaged window ends the wait early to look again
            return 0.0
        self._model_open("prepare")
        if self._prepare_waiting:
            # The wait ended: the line it set goes, back to what it said before it (the count of
            # typed failures, if any, or nothing).
            self._prepare_waiting = False
            if self._prepare_failures:
                self.health.note(
                    "prepare",
                    f"{self._prepare_failures} preparation(s) ended in a typed failure since start",
                )
            else:
                self.health.ok("prepare")
        with self._work():
            # Only the model run holds the lock; the notice and proposals run after it.
            report = await prepare_next(
                self._ctx,
                self.store,
                deps,
                self._notice_adapter(channel),
                self._clock,
                self._prepare_state,
                blocking=self._parts.blocking,
                model_lock=self.model_lock,
                research=self._research,
                before_model=self._owner_first,
            )
        if report.unreachable:
            # The model refused the connection: that attempt asked nothing and is tried again
            # later. The next candidates would meet the same closed door and each use up an
            # attempt, so this look ends here, as triage does.
            if not self.health.failing("prepare"):
                log_activity("run", "model_unavailable")
            self.health.fail("prepare", "model unavailable")
            self.health.set_model("unavailable")
            self._prepare_unreachable = True
            self._prepare_failures += report.failed
            return TRIAGE_UNAVAILABLE_WAIT_S
        if self._prepare_unreachable and (report.prepared or report.retried or report.failed):
            # A run got through to the model again, so the "model unavailable" line goes. A pass
            # that only skipped the waiting candidate proves nothing and leaves it.
            self._prepare_unreachable = False
            if report.prepared:
                self.health.set_model("resident")
            if self._prepare_failures:
                self.health.note(
                    "prepare",
                    f"{self._prepare_failures} preparation(s) ended in a typed failure since start",
                )
            else:
                self.health.ok("prepare")
        if report.failed:
            # Terminal for that revision and recorded as a typed run; shown, not retried.
            self._prepare_failures += report.failed
            self.health.note(
                "prepare",
                f"{self._prepare_failures} preparation(s) ended in a typed failure since start",
            )
        elif (report.notices_failed and not self._in_quiet_hours()) or report.effects_refused:
            self.health.fail("prepare", "a notice or proposal was not delivered")
        elif not self._prepare_failures and not self._prepare_unreachable:
            self.health.ok("prepare")
        # A pass whose notice could not be delivered is retried on the idle schedule, so a
        # silent channel cannot make this a hot loop.
        if report.worked and not report.notices_failed:
            self._prepare_idle.busy()
            return 0.0
        # Nothing to prepare: wait for triage to say a task changed, with the backed-off look as
        # the fallback (a retry that comes due on its own clock, another process's write).
        await self._wait_for(wake, self._prepare_idle.idle(idle))
        return 0.0

    # --- the owner's questions (D4.11) ------------------------------------------------------

    def _fresh_questions(
        self, deps: AskDeps, limit: int, channel: OwnerChannelPort | None
    ) -> tuple[Turn, ...]:
        """Stored questions without a reply that are still worth answering, oldest first, across
        the three interfaces. A question older than `stale_after` (a long outage) gets no late
        answer. `channel` is the one the caller captured, never the live attribute (AD-38 R7):
        with none, Telegram questions are not offered (they wait), app and terminal ones are. A
        `CliAsk` terminal turn (`cli_<hex>`) is never offered: that process answers it."""
        since = self._clock.now() - deps.stale_after
        return deps.log.unanswered(
            self._ask_ctx, since, limit, routed=True, telegram=channel is not None
        )

    async def _owner_first(self) -> None:
        """Background model work (triage, preparation) lets a waiting question go first: while
        one is stored and unanswered, wait before asking for the model lock. Bounded, and skipped
        while the ask step itself is failing, so it can never starve the background work. What
        already holds the lock is not interrupted (one GPU job at a time, no preemption)."""
        deps = self._ask
        if deps is None:
            return
        channel = self._channel  # captured once: the whole wait looks through the same state
        waited = 0.0
        while waited < ASK_YIELD_MAX_S and not self._stopping and not self.health.failing("ask"):
            waiting = await self._parts.blocking(lambda: self._fresh_questions(deps, 1, channel))
            if not waiting:
                return
            await self._sleep(ASK_YIELD_S)
            waited += ASK_YIELD_S

    def wake_ask(self) -> None:
        """A question may have been stored: the ask step looks now instead of at its next fallback
        look. Called from the event loop's thread (the poller step does, after a poll that returned
        updates)."""
        self._ask_wake.set()

    def wake_model_work(self) -> None:
        """Events were published or an obligation changed: triage and preparation look now
        instead of at their next idle look. Call it from the event loop's thread."""
        self._triage_wake.set()
        self._prepare_wake.set()

    async def _wait_for_question(self, wake: anyio.Event) -> None:
        await self._wait_for(wake, ASK_IDLE_S)

    async def _wait_for(self, wake: anyio.Event, seconds: float) -> None:
        """Idle until woken or until `seconds` pass (on the injected sleep, so tests keep
        virtual time)."""
        async with anyio.create_task_group() as tg:

            async def timer() -> None:
                await self._sleep(seconds)
                tg.cancel_scope.cancel()

            async def woken() -> None:
                await wake.wait()
                tg.cancel_scope.cancel()

            tg.start_soon(timer)
            tg.start_soon(woken)

    async def _ask_step(self) -> float:
        """Answer the oldest stored question: one episode (at most 8 calls and 120 s, thinking
        off) under the model lock, then the reply through the effects path. The loop that
        received the question only stored it; this step is the one caller of the model, so a
        crash loses nothing (an unanswered question is found again) and an answered question is
        never asked twice (the reply is stored before it is sent)."""
        deps = _need(self._ask)
        channel = self._channel  # captured once; None is a closed Telegram channel
        # A fresh event before the look, so a question stored after the look still wakes the wait.
        wake = self._ask_wake = anyio.Event()
        if self.store.recovery.is_recovering():
            return ASK_IDLE_S  # like reminders and notices, held back during a recovery fence
        with self._work():
            if channel is not None:
                await self._retry_undelivered(channel)  # Telegram answers only (DR1b)
            await self._answer_expired(deps, channel)
            pending = await self._parts.blocking(lambda: self._fresh_questions(deps, 1, channel))
            answered = True
            if pending:
                answered = await self._answer(deps, channel, pending[0])
        if not answered:
            # The model did not take the question and nothing was done for it: it stays stored
            # and is asked again, so the owner gets the model's answer and never a fixed line.
            self.health.note("ask", "a question is waiting for the model")
            return ASK_MODEL_RETRY_S
        self.health.ok("ask")
        if pending:
            return 0.0
        await self._wait_for_question(wake)
        return 0.0

    async def _facts_step(self) -> float:
        """Read the owner's answered chat messages for durable facts (D4.17f). One message per
        pass, one model call, under the model lock and after a waiting question has gone first, so
        a reply is never delayed by it. A model that is down is waited out; a message is read once
        (`pa.agents.owner_facts`)."""
        deps = self._ask
        if deps is None or not deps.owner_facts:
            return ASK_IDLE_S
        # Asked before a message is marked: a hosted model that is not taking calls would refuse
        # inside the read, which counts as a try, and two tries give a message up for good.
        held = self._hold_for_model("owner_facts", deps.model)
        if held is not None:
            return held
        self._model_open("owner_facts")
        wake = self._facts_wake = anyio.Event()
        channel = self._channel
        await self._owner_first()
        if await self._parts.blocking(lambda: self._fresh_questions(deps, 1, channel)):
            return ASK_YIELD_S  # a question still waits: this pass is not worth the owner's time
        with self._work():
            outcome = await run_owner_facts_pass(
                self._ask_ctx,
                model=deps.model,
                clock=self._clock,
                log=deps.log,
                notes=OwnerNotes(self.store, self._clock),
                blocking=self._parts.blocking,
                state=self._facts_state,
                lock=self.model_lock,
            )
        self.health.ok("owner_facts")
        if outcome.worked:
            return ASK_YIELD_S  # yield: a question that arrived meanwhile takes the lock first
        if outcome.unavailable:
            return TRIAGE_UNAVAILABLE_WAIT_S
        await self._wait_for(wake, float(self._settings.run_triage_idle_s))
        return 0.0

    async def _skill_learner_step(self) -> float:
        """Look at the owner's recent messages for something asked repeatedly and, if a skill came
        of it, say so with an Undo button (AD-33, D4.17j). One model call at most per look and one
        look every six hours (`pa.agents.skill_learner`), under the model lock and after a waiting
        question has gone first. This step only asks the pass whether a look is due."""
        deps = self._ask
        undos = None if deps is None else deps.skill_undos
        if deps is None or undos is None:
            return LEARNER_CHECK_S
        # As for owner facts: a look that the hosted model would refuse is not started, so it
        # is neither marked nor counted against the day.
        held = self._hold_for_model("skill_learner", deps.model)
        if held is not None:
            return held
        self._model_open("skill_learner")
        channel = self._channel
        await self._owner_first()
        if await self._parts.blocking(lambda: self._fresh_questions(deps, 1, channel)):
            return ASK_YIELD_S  # a question still waits: this pass is not worth the owner's time
        with self._work():
            outcome = await run_skill_learner_pass(
                self._ask_ctx,
                model=deps.model,
                clock=self._clock,
                log=deps.log,
                registry=SkillRegistry(self.store, self._clock),
                blocking=self._parts.blocking,
                state=self._learner_state,
                lock=self.model_lock,
            )
        self.health.ok("skill_learner")
        if outcome.learned is not None and channel is not None:
            # The skill is stored; a notice that could not be sent only loses the Undo button,
            # and the skill stays in `/skills`, where it can be turned off or deleted.
            adapter = channel.adapter
            learned = outcome.learned
            code = undos.offer(
                Binding(str(self._ask_ctx.owner_id), TELEGRAM_CHANNEL, adapter.chat_id),
                LearnedSkill(learned.name, learned.content_hash),
            )
            notices = TelegramSkillNotices(self._ask_ctx, self.store, adapter, self._clock)
            failed = await self._parts.blocking(
                lambda: notices.present(code, learned.name, learned.description, learned.body)
            )
            if failed is not None:
                _LOG.warning("skill_learner notice not sent (%s)", failed.value)
        if outcome.worked:
            return ASK_YIELD_S
        if outcome.unavailable:
            return TRIAGE_UNAVAILABLE_WAIT_S
        return LEARNER_CHECK_S

    async def _action_workflow_step(self) -> float:
        """Draft, check and keep learned action workflows in idle time (AD-35): after a waiting
        question, under the model lock, with the passes of `pa.action_workflows.idle`."""
        deps = self._ask
        services = None if deps is None else deps.action_workflows
        if deps is None or services is None:
            return ACTION_WORKFLOW_CHECK_S
        held = self._hold_for_model("action_workflows", deps.model)
        if held is not None:
            return held
        self._model_open("action_workflows")
        channel = self._channel
        if deps.awf_channel is not None:
            deps.awf_channel.port = channel
        await self._owner_first()
        if await self._parts.blocking(lambda: self._fresh_questions(deps, 1, channel)):
            return ASK_YIELD_S
        with self._work():
            outcome = await action_workflow_pass(
                services,
                model=deps.model,
                model_lock=self.model_lock,
                blocking=self._parts.blocking,
                ctx=self._ask_ctx,
                channel=channel,
                undos=deps.skill_undos,
                clock=self._clock,
            )
        self.health.ok("action_workflows")
        if outcome.worked:
            return ASK_YIELD_S
        if outcome.unavailable:
            return TRIAGE_UNAVAILABLE_WAIT_S
        return ACTION_WORKFLOW_CHECK_S

    async def _skill_work_step(self) -> float:
        """Draft a workflow and test it alone, in idle time (AD-33 part 2, D7.3): at most one
        review (two model calls, under the model lock, 30 minutes apart, `REVIEWS_PER_DAY` a day)
        and at most one model-free development validation (5 minutes apart) per look. It never
        activates anything; a passed report only lets `_workflow_offer_step` ask the owner."""
        deps = self._ask
        if deps is None or deps.skill_undos is None:
            return SKILL_WORK_CHECK_S
        channel = self._channel
        await self._owner_first()
        if await self._parts.blocking(lambda: self._fresh_questions(deps, 1, channel)):
            return ASK_YIELD_S  # a question still waits: the owner's turn comes first
        if self._settings.mode is RuntimeMode.PERSONAL:
            registry = SkillRegistry(self.store, self._clock)
            if await self._parts.blocking(lambda: ensure_learning_policy(registry, self._ask_ctx)):
                _LOG.info("skill_work learning_on (development; the owner switches each on)")
        with self._work():
            outcome = await run_background_pass(
                self._worker_ctx,
                model=deps.model,
                store=self.store,
                clock=self._clock,
                blocking=self._parts.blocking,
                state=self._background_state,
                lock=self.model_lock,
            )
        self.health.ok("skill_work")
        if outcome.review is not None and outcome.model_calls:
            return ASK_YIELD_S  # the model ran: let a waiting question take the lock first
        return SKILL_WORK_CHECK_S

    async def _workflow_offer_step(self) -> float:
        """Tell the owner about a workflow whose checks passed, with a Switch on button (AD-33
        part 2). No model call and no write: it reads the registry and sends at most one notice
        per version. Switching on is the owner's tap (`pa.channel.workflow_switch`)."""
        deps = self._ask
        undos = None if deps is None else deps.skill_undos
        channel = self._channel
        if undos is None or channel is None:
            return WORKFLOW_OFFER_CHECK_S
        adapter = channel.adapter
        await self._parts.blocking(
            lambda: offer_pending(self._ask_ctx, self.store, adapter, self._clock, undos.workflows)
        )
        self.health.ok("workflow_offers")
        return WORKFLOW_OFFER_CHECK_S

    async def _answer_expired(self, deps: AskDeps, channel: OwnerChannelPort | None) -> None:
        """Questions too old to answer (the machine slept, or the model work ahead of them took
        too long) used to vanish without a word. The reply says so with no model, and is stored
        first, so a restart cannot send it twice. Only the last day's questions are apologised
        for, and never a `CliAsk` terminal turn (its process answers it).

        The apology goes only to where the question was asked. Telegram turns get one message in
        the transport language of the newest Telegram turn of the batch; with no channel they are
        not selected, so no apology is stored that nobody is sent. An app or terminal turn gets the
        apology stored as its own reply in its own transport language, and nothing is sent."""
        now = self._clock.now()
        blocking = self._parts.blocking
        expired = await blocking(
            lambda: deps.log.expired_unanswered(
                self._ask_ctx,
                before=now - deps.stale_after,
                since=now - EXPIRED_REPLY_WINDOW,
                limit=EXPIRED_REPLY_BATCH,
                routed=True,
                telegram=channel is not None,
            )
        )
        if not expired:
            return
        telegram_turns = [t for t in expired if t.interface is OwnerInterface.TELEGRAM]
        if telegram_turns and channel is not None:
            # The transport's language for that message if the channel keeps one (Telegram sends
            # the sender's language code and forgets it with the process), else English. The text
            # is never guessed from the owner's words.
            message_id = telegram_turns[-1].provider_message_id or ""
            language = (
                channel.languages.lookup(message_id) or DEFAULT_LANGUAGE
                if isinstance(channel, LanguagePort)
                else DEFAULT_LANGUAGE
            )
            text = fallback("stale", language)
            sent = [
                await blocking(
                    lambda turn=turn: deps.log.record_reply(
                        self._ask_ctx, turn, text, plan={"outcome": "expired"}
                    )
                )
                for turn in telegram_turns
            ]
            if any(reply is not None for reply in sent):
                await self._deliver(channel, telegram_turns[-1].provider_message_id or "", text)
        for turn in expired:
            if turn.interface not in (OwnerInterface.APP, OwnerInterface.TERMINAL):
                continue
            own = fallback("stale", self.language_for(turn) or DEFAULT_LANGUAGE)
            await blocking(
                lambda turn=turn, own=own: deps.log.record_reply(
                    self._ask_ctx, turn, own, plan={"outcome": "expired"}
                )
            )

    async def _answer(self, deps: AskDeps, channel: OwnerChannelPort | None, turn: Turn) -> bool:
        """Answer one stored question. False when the model did not take it and nothing was
        done for it (voice on): no reply is stored, so the next look asks again.

        A Telegram turn takes the path it always had, through the channel the caller captured.
        An app or terminal turn is answered the same way and its reply is stored, never sent:
        no typing, no outbox action, nothing that could reach Telegram (AD-38 R2). A turn whose
        interface is unknown (a reader that did not join) is recorded and sent nowhere."""
        blocking = self._parts.blocking
        interface = turn.interface
        if interface is None:
            return await self._record_unrouted(deps, turn)
        if not self._owns_connection(turn, channel):
            return await self._record_connection_changed(deps, turn)
        outbound = _need(channel) if interface is OwnerInterface.TELEGRAM else None
        typing = outbound if isinstance(outbound, TypingPort) else None
        composed: _Composed | None = None
        failure: Exception | None = None
        # The episode belongs to the answer, not to the compose step, so a failure can say how
        # many model calls it already spent (a question is retried only after zero).
        budget = ChatBudget(EpisodeBudget(episode_id=EpisodeId(new_id("episode"))))
        self._active = (turn.turn_id, budget)
        # The typing bubble runs while the question waits for the lock and while the model
        # works; the loop sent the first one when it accepted the question.
        async with anyio.create_task_group() as tg:
            if typing is not None:
                tg.start_soon(self._keep_typing, typing)
            try:
                composed = await self._compose(deps, turn, budget)
            except Exception as exc:  # a bug or a store fault; handled below, outside the group
                failure = exc
            finally:
                self._active = None
                tg.cancel_scope.cancel()
        if composed is None:
            attempts = self._ask_attempts.get(turn.seq, 0) + 1
            self._ask_attempts[turn.seq] = attempts
            spent = budget.episode.calls_used
            if attempts < ASK_MAX_ATTEMPTS and failure is not None and spent == 0:
                raise failure  # the loop's backoff retries the same question once
            # After a model call the question is never asked again: the model has run (and a tool
            # may have changed something), so the owner gets the fixed line instead.
            # The class of the fault is recorded, never its text (D4.17k).
            reason = {"reason": "compose_failed", "reason_detail": type(failure).__name__}
            log_activity("chat", "compose_failed")
            composed = _Composed(
                await self._in_own_words(
                    fallback("unreliable", self.language_for(turn)), "failure"
                ),
                (),
                {"outcome": "unreliable", **reason},
            )
        elif self._asks_again(turn, composed):
            return False
        self._ask_unreliable.pop(turn.seq, None)
        final = composed
        # Record first, then send: a crash between the two loses one answer (the owner asks
        # again) but can never ask the model the same question a second time.
        stored = await blocking(
            lambda: deps.log.record_reply(
                self._ask_ctx, turn, final.text, cited=final.cited, plan=final.plan
            )
        )
        self._ask_attempts.pop(turn.seq, None)
        if stored is None:
            return True  # the question was erased (/forget chat) or answered meanwhile
        if not await blocking(lambda: deps.log.live_cited(self._ask_ctx, final.cited)):
            # A source the answer rests on was erased or retracted while the model worked: the
            # stored text goes (the triggers only see sources that go after the reply exists)
            # and nothing is sent.
            await blocking(lambda: deps.log.erase_reply(self._ask_ctx, turn))
            return True
        if outbound is None:
            if self._hold_without_a_channel(deps, turn, final):
                log_activity("chat", "interface_dropped")
            self._facts_wake.set()
            return True
        channel = outbound
        await self._deliver(
            channel,
            turn.provider_message_id or "",
            final.send_text or final.text,
            final.template,
            # Style belongs to the stored text; a pointer sent in its place has none.
            None if final.send_text else final.format,
        )
        if final.private_text:
            # Its own message with its own key: the code is never in the reply, the log or the
            # model's context, and minimal mode does not hold it back.
            await self._deliver(
                channel,
                f"{turn.provider_message_id or ''}:private",
                final.private_text,
                final.private_template,
            )
        await self._show_confirmations(channel, turn, final.confirmations)
        await self._show_edits(channel, turn, final.edits)
        self._facts_wake.set()  # the reply is out: the owner's message may now be read for facts
        return True

    def _hold_without_a_channel(self, deps: AskDeps, turn: Turn, final: _Composed) -> bool:
        """What an app or terminal answer asked the owner to confirm (AD-38 R5, H1b-A). Returns
        True when something was dropped, which the caller records as `interface_dropped` (a line
        with no content).

        A loopback app or terminal turn holds each edit in the book, bound to its interface
        (never a Telegram send: R2) and shown only by the confirmations list; no code or notice
        is made, so the book code is never stored anywhere else. A calendar confirmation already
        waits in `actions`. The private text of a site proposal is dropped, never stored, sent or
        logged: its item is already in the sites book. Anything else is dropped and reported; a
        `lan` turn asks for nothing (`TurnLimits.confirm` is off), so for it any such result is
        dropped."""
        holds = (
            turn.interface in {OwnerInterface.APP, OwnerInterface.TERMINAL}
            and turn_origin(turn) != "lan"
        )
        dropped = False
        if final.edits:
            book = deps.chat_edits
            interface = turn.interface
            if holds and book is not None and turn.resource_id and interface is not None:
                binding = Binding(str(self._ask_ctx.owner_id), interface.value, turn.resource_id)
                for edit in final.edits:
                    book.hold(binding, edit, asked_in=interface)
            else:
                dropped = True
        if final.confirmations and not holds:
            dropped = True
        if final.private_text and not (holds and final.private_template == SITES_PROPOSAL_TEMPLATE):
            dropped = True
        return dropped

    @staticmethod
    def _owns_connection(turn: Turn, channel: OwnerChannelPort | None) -> bool:
        """Is the turn's connection the one its interface owns now (H1a-2)? A Telegram turn
        belongs to the open channel's connection; an app or terminal turn to the local owner
        connection. After a re-pair an unanswered turn of the old bot is neither, and an app turn
        that an earlier design left on the Telegram connection is not either: answering it would
        run an agent bound to the old connection and send into the new chat."""
        if turn.interface is OwnerInterface.TELEGRAM:
            return channel is not None and turn.connection_id == channel.adapter.connection_id
        return turn.connection_id == LOCAL_OWNER_CONNECTION_ID

    async def _record_connection_changed(self, deps: AskDeps, turn: Turn) -> bool:
        """A turn on a connection its interface no longer owns gets the fixed "ask again" line,
        stored and sent nowhere: no model call, no agent, no task or intent key on the old
        connection, one content-free activity line."""
        log_activity("chat", "connection_changed")
        text = fallback("stale", self.language_for(turn))
        plan: dict[str, object] = {"outcome": "expired", "reason": "connection_changed"}
        await self._parts.blocking(
            lambda: deps.log.record_reply(self._ask_ctx, turn, text, plan=plan)
        )
        return True

    async def _record_unrouted(self, deps: AskDeps, turn: Turn) -> bool:
        """A turn whose interface is unknown is never answered by a model and never sent: its
        reply is the fixed "could not finish" line, stored, with a content-free activity line."""
        log_activity("chat", "interface_unknown")
        text = fallback("unreliable", self.language_for(turn))
        plan: dict[str, object] = {"outcome": "unreliable", "reason": "interface_unknown"}
        await self._parts.blocking(
            lambda: deps.log.record_reply(self._ask_ctx, turn, text, plan=plan)
        )
        return True

    # --- the voice (D4.18) --------------------------------------------------------------------

    def _voice_on(self) -> bool:
        return self._settings.voice == "model"

    def _asks_again(self, turn: Turn, composed: _Composed) -> bool:
        """True when this turn's result must not be sent and the question is asked again: the
        voice is on, no tool ran and no result line exists (so nothing can happen twice), and
        the model either could not be reached or gave output that could not be used a few
        times. A turn that did anything keeps the old rule: it is never run a second time."""
        if self._voice_writer() is None:
            return False
        plan = composed.plan
        if plan.get("tools") or plan.get("record_lines"):
            return False
        outcome = plan.get("outcome")
        if plan.get("reason") == "model_waiting":
            # A hosted wait (no key, a cap, the budget, a pause) ends only with time or the
            # owner, and the voice cannot speak meanwhile either: the owner gets the one sentence
            # for the reason now, and the background passes see the turn answered.
            return False
        if outcome == ChatOutcome.MODEL_UNAVAILABLE.value:
            log_activity("chat", "asked_again")
            return True
        if outcome == ChatOutcome.UNRELIABLE.value:
            tries = self._ask_unreliable.get(turn.seq, 0) + 1
            self._ask_unreliable[turn.seq] = tries
            if tries < ASK_UNRELIABLE_TRIES:
                log_activity("chat", "asked_again")
                return True
        return False

    def _voice_writer(self) -> VoiceWriter | None:
        if not self._voice_on() or self._voice_failed:
            return None
        if self._voice is None:
            model = next(
                (
                    deps.model
                    for deps in (self._ask, self._briefing, self._triage, self._prepare)
                    if deps is not None and deps.model is not None
                ),
                None,
            )
            if model is None:
                return None
            try:
                self._voice = VoiceWriter(model, sleep=self._sleep)
            except PaError:
                self._voice_failed = True  # an unguarded model: notices stay as code wrote them
                return None
        return self._voice

    async def _speak(self, text: str, kind: str) -> tuple[str | None, bool]:
        """`(rewrite, unavailable)` for one notice: one writer run under the model lock.
        `unavailable` also covers a model that stayed busy for the whole wait and a hosted
        model that is not taking calls."""
        writer = self._voice_writer()
        if writer is None:
            return None, False
        if self._hold_for_model("voice", writer.model) is not None:
            return None, True
        self._model_open("voice")
        with anyio.move_on_after(VOICE_LOCK_WAIT_S):
            async with self.model_lock:
                result = await writer.write(text, kind)
            if result.text is not None:
                log_activity("voice", "written", count=result.calls)
                self.health.ok("voice")
            elif result.unavailable:
                self.health.note("voice", "waiting for the model to write a notice")
            else:
                log_activity("voice", "not_used", count=result.calls)
            return result.text, result.unavailable
        return None, True

    def _speak_from_thread(self, text: str, kind: str) -> tuple[str | None, bool]:
        """`_speak` for the channel adapter, which sends from a worker thread."""
        try:
            return anyio.from_thread.run(self._speak, text, kind)
        except RuntimeError:
            return None, False  # not one of the supervisor's worker threads: send it as it is

    async def _in_own_words(self, text: str, kind: str) -> str:
        """A fixed line said by the voice when it is on and the model answers, else the line."""
        spoken, _ = await self._speak(text, kind)
        return spoken or text

    def _bind_stop(self, channel: OwnerChannelPort) -> None:
        if isinstance(channel, StopPort):
            channel.set_stop(self._stop_active)

    def _bind_voice(self, channel: OwnerChannelPort) -> None:
        adapter = channel.adapter
        if self._voice_on() and isinstance(adapter, VoicePort):
            adapter.set_voice(self._speak_from_thread)
            # The gateway asks it before a notice is proposed, so no model runs after a claim.
            self.store.notice_voice = adapter.voice_for

    async def _show_confirmations(
        self,
        channel: OwnerChannelPort,
        turn: Turn,
        confirmations: tuple[ConfirmationRequest, ...],
    ) -> None:
        """Put each confirmation the chat agent asked for in front of the owner as one notice with
        a Confirm and a Cancel button (`TelegramConfirmations`, which mints the one-use token, so
        there is exactly one token per request and the model never holds it). A tap is handled by
        the channel's tap handler. When the notice could not be shown the owner is told with the
        typed `Not done` line, so a request never just disappears."""
        if not confirmations:
            return
        if self._confirmations is None or self._confirmations_adapter is not channel.adapter:
            self._confirmations = TelegramConfirmations(
                self._ask_ctx, self.store, channel.adapter, self._clock
            )
            self._confirmations_adapter = channel.adapter
        port = self._confirmations
        for index, request in enumerate(confirmations):
            result = await self._parts.blocking(partial(port.present, request))
            if result.status is ConfirmationStatus.NOT_DONE:
                await self._deliver(
                    channel, f"{turn.provider_message_id or ''}:confirm{index}", result.line
                )

    async def _show_edits(
        self, channel: OwnerChannelPort, turn: Turn, edits: tuple[HeldEdit, ...]
    ) -> None:
        """Put each task or note change a tainted chat turn asked for in front of the owner as one
        notice with Yes and No buttons (D4.20, `pa.channel.edit_confirm`). The one-use code is
        held in the book the tap handler shares (`SkillUndos.edits`). When no book is wired or the
        notice could not be shown, the owner is told with the typed `Not done` line."""
        if not edits:
            return
        deps = self._ask
        book = None if deps is None else deps.chat_edits
        language = self.language_for(turn)
        for index, edit in enumerate(edits):
            if book is None:
                line = not_done(ErrorCategory.SOURCE_UNAVAILABLE.value, language)
            else:
                result = await self._parts.blocking(
                    partial(
                        present_edit,
                        self._ask_ctx,
                        self.store,
                        channel.adapter,
                        self._clock,
                        book,
                        edit,
                        language,
                    )
                )
                if result.status is not ConfirmationStatus.NOT_DONE:
                    continue
                line = result.line
            await self._deliver(channel, f"{turn.provider_message_id or ''}:edit{index}", line)

    async def _deliver(
        self,
        channel: OwnerChannelPort,
        message_id: str,
        text: str,
        template: str | None = None,
        format: str | None = None,
    ) -> None:
        refusals: list[ErrorCategory] = []
        stored: list[str] = []
        held = send_hold(channel.adapter)
        outcome = await self._parts.blocking(
            lambda: deliver_owner_answer(
                self._ctx,
                self.store,
                channel.adapter,
                self._clock,
                provider_message_id=message_id,
                text=text,
                template=template or ANSWER_TEMPLATE,
                format=format,
                refusals=refusals,
                action_ref=stored,
            )
        )
        await self._settle_answer(
            message_id,
            outcome,
            held or send_hold(channel.adapter),
            refusals,
            stored[0] if stored else None,
        )

    async def _redeliver(self, channel: OwnerChannelPort, message_id: str, action_id: str) -> None:
        """Send a queued answer again from its stored action; nothing is proposed anew."""
        refusals: list[ErrorCategory] = []
        held = send_hold(channel.adapter)
        outcome = await self._parts.blocking(
            lambda: deliver_stored_answer(
                self._ctx, self.store, channel.adapter, self._clock, action_id, refusals
            )
        )
        await self._settle_answer(
            message_id, outcome, held or send_hold(channel.adapter), refusals, action_id
        )

    async def _settle_answer(
        self,
        message_id: str,
        outcome: DispatchOutcome | None,
        held: str | None,
        refusals: list[ErrorCategory],
        action_id: str | None,
    ) -> None:
        now = self._clock.now()
        # A hold that ended between the supervisor's look and the outbox's shows up as a refusal
        # in the `known_not_sent` category: it is a hold all the same.
        is_held = held is not None or ErrorCategory.KNOWN_NOT_SENT in refusals
        if outcome is None and is_held and action_id is not None:
            # A hold (an outage, a flood wait, a stopped token) is not a refusal of this answer:
            # nothing was claimed, the stored action is still `ready`, and it is sent from that
            # row when the hold ends. Only its ID is kept, in memory, lost on restart.
            self._undelivered.setdefault(message_id, (action_id, 0, now, now))
            self.health.fail("ask_delivery", "an answer waits for the channel")
        elif outcome is DispatchOutcome.KNOWN_NOT_SENT and action_id is not None:
            # Provably not sent (the gateway retries these): keep the stored action, try again on
            # the next passes. An unknown outcome is never sent again.
            self._undelivered.setdefault(message_id, (action_id, 0, now + ASK_RETRY_DELAY, now))
            self.health.fail("ask_delivery", "an answer was not delivered")
        elif outcome is DispatchOutcome.UNKNOWN:
            self._undelivered.pop(message_id, None)
            self.health.fail("ask_delivery", "an answer's delivery is unknown")
        elif outcome is None:
            # Nothing was sent from here (inactive control connection, an expired, cancelled or
            # erased action, a refused proposal). Not a success: a lost approval line must show
            # in /status. It is not retried; the owner can ask again.
            self._undelivered.pop(message_id, None)
            if action_id is not None:  # nothing may sit stored after the map forgot it
                await self._parts.blocking(
                    partial(discard_held_answer, self._ctx, self.store, self._clock, action_id)
                )
            why = ", ".join(sorted({c.value for c in refusals}))
            detail = f"an answer was not sent ({why})" if why else "an answer was not sent"
            self.health.fail("ask_delivery", detail)
        else:
            self._undelivered.pop(message_id, None)
            self.health.clear("ask_delivery")

    async def _retry_undelivered(self, channel: OwnerChannelPort) -> None:
        # First the command replies a hold kept from going out (the poller never redelivers a
        # handled update), then the chat answers kept in memory.
        replies = await self._parts.blocking(
            lambda: deliver_held_replies(self._ctx, self.store, channel.adapter, self._clock)
        )
        notes = [*replies.reasons]
        if replies.dropped:
            notes.append(f"{replies.dropped} dropped after {_HELD_MINUTES} minutes")
        if replies.failed:
            # The last attempt is spent and the scan no longer finds it: the outbox line fails
            # until a later pass delivers something.
            self._outbox_failed = "reply delivery failed"
        if notes:
            detail = "a held reply was not sent (" + ", ".join(notes) + ")"
            self.health.note("reply_delivery", detail)
        else:
            self.health.clear("reply_delivery")
        # After a restart the map is empty: age stored answers out by their own rows too.
        await self._parts.blocking(
            lambda: sweep_stale_answers(self._ctx, self.store, channel.adapter, self._clock)
        )
        now = self._clock.now()
        for message_id, (action_id, _tries, _due, queued) in list(self._undelivered.items()):
            if now - queued > HELD_MAX_AGE:
                del self._undelivered[message_id]
                await self._parts.blocking(
                    partial(discard_held_answer, self._ctx, self.store, self._clock, action_id)
                )
                self.health.fail(
                    "ask_delivery",
                    f"an answer was dropped: held for more than {_HELD_MINUTES} minutes",
                )
        if send_hold(channel.adapter) is not None:
            return  # a hold is not a failed try: the answers wait without using theirs up
        for message_id, (action_id, tries, due, queued) in list(self._undelivered.items()):
            if due > now:
                continue  # an outage is given time; not three tries in a row
            if tries + 1 >= ASK_DELIVERY_TRIES:
                del self._undelivered[message_id]  # given up; the owner can ask again
                await self._parts.blocking(
                    partial(discard_held_answer, self._ctx, self.store, self._clock, action_id)
                )
                continue
            self._undelivered[message_id] = (
                action_id,
                tries + 1,
                now + ASK_RETRY_DELAY * (tries + 2),
                queued,
            )
            await self._redeliver(channel, message_id, action_id)

    async def _keep_typing(self, typing: TypingPort) -> None:
        while True:
            await self._sleep(TYPING_PERIOD_S)
            await self._parts.blocking(typing.send_typing)

    async def _compose(self, deps: AskDeps, turn: Turn, budget: ChatBudget) -> _Composed:
        """The text to send for one question, and what it was built from: one turn of the chat
        agent, under the model lock. Every database read and write is its own short call in a
        worker, so no transaction is open across the model."""
        return await self._chat_turn(deps, turn, budget)

    async def _chat_turn(self, deps: AskDeps, turn: Turn, budget: ChatBudget) -> _Composed:
        """One owner turn through the chat agent (AD-30): the same path the `john` session takes.
        The question is already stored, so the turn has its ID before the first tool call."""
        parts = deps.chat_agent
        agent = self._chat_agent_for(deps, parts, turn)
        # A `lan` turn writes nothing and never holds one. Telegram shows a confirmation as a
        # notice; the app and the terminal hold it for their own lists (H1b-A, H2a part D).
        limits = TurnLimits(
            writes=turn_origin(turn) != "lan",
            confirm=turn.interface
            in {OwnerInterface.TELEGRAM, OwnerInterface.APP, OwnerInterface.TERMINAL}
            and turn_origin(turn) != "lan",
        )
        async with self.model_lock:
            self.health.model_starting()  # a real question is about to reach the model
            result = await answer_chat(
                agent,
                self._ask_ctx,
                turn,
                budget=budget,
                language=self.language_for(turn),
                minimal=deps.minimal_replies,
                limits=limits,
            )
        self.health.set_model(
            "unavailable" if result.outcome is ChatOutcome.MODEL_UNAVAILABLE else "resident"
        )
        return _Composed(
            result.text,
            result.cited,
            result.plan,
            result.send_text,
            None,
            result.confirmations,
            result.private_text,
            result.template,
            result.format,
            result.edits,
        )

    def _chat_agent_for(self, deps: AskDeps, parts: ChatParts, turn: Turn) -> ChatAgent:
        """The chat agent for this turn's chat and connection, built from the one `ChatParts`
        (model, store, owner entity, sites) and cached by that pair. The pair is the turn's own
        stored resource and connection, never a message field, so a task, a held-edit preview, a
        calendar intent key and a command the model runs all carry the chat the question came
        from: the Telegram chat, the app's, the terminal's."""
        chat_id, connection_id = turn.resource_id, turn.connection_id
        if chat_id is None or connection_id is None:
            raise RuntimeError("a turn is answered only after its event was joined")
        key = (connection_id, chat_id)
        agent = self._chat_agents.get(key)
        if agent is None:
            from pa.ops.onboarding import find_owner_entity  # local: onboarding imports this module

            entity = find_owner_entity(self.store, self._ask_ctx)
            agent = parts.agent(
                deps.model,
                self._clock,
                self.store,
                owner_id=self._ask_ctx.owner_id,
                control_connection_id=ConnectionId(connection_id),
                control_chat_id=chat_id,
                owner_entity=entity if entity is not None else EntityId("no_owner_entity_yet"),
                blocking=self._parts.blocking,
                sites=self._sites,
                browser_sites=self.browser_sites,
            )
            self._chat_agents[key] = agent
        return agent

    def interface_connection(self) -> InterfaceConnection:
        """The control connection an app or terminal question is stored on (H1a-2): always the
        local owner connection, whatever the state of Telegram. Code creates it here at the first
        question (idempotent). Blocking (a store read and, once, a write).

        `OK` with that connection when it is active; `PAUSED` when the row exists and is not
        active (a hand-edited database: nothing here changes it back). `NONE` and `AMBIGUOUS` are
        no longer produced."""
        from pa.appserver.chat import InterfaceConnection, InterfaceState

        local = ensure_local_owner_connection(self.store, self._ask_ctx, self._clock)
        if local.state is not ConnectionState.ACTIVE or local.provider != LOCAL_OWNER_PROVIDER:
            return InterfaceConnection(InterfaceState.PAUSED)
        return InterfaceConnection(InterfaceState.OK, local.connection_id)

    async def _index_step(self) -> float:
        """Chunk what sync published and give each chunk a vector (hybrid profile only).

        Bounded: at most `INDEX_BATCHES` chunking batches and one `embed_pending` call (itself
        capped) per pass, then a pause unless there was work. Chunking needs no model, so it runs
        in a worker thread with no lock. Embedding is a GPU job like any other: it waits for a
        waiting owner question (`_owner_first`), takes the model lock, and then runs in a worker
        thread with no transaction open across the embedder, which is a network call. Missing
        vectors are a degraded state shown in the health lines, never a failure: search stays
        lexical until the embedding model answers."""
        index = _need(self._index)
        with self._work():
            indexed = await self._parts.blocking(lambda: self._chunk_pass(index))
        report: EmbedReport | None = None
        dense = index.dense
        if dense is not None:
            await self._owner_first()
            async with self.model_lock:
                with self._work():
                    report = await self._parts.blocking(lambda: dense.embed_pending(self._ctx))
        self._record_index_health(report)
        embedded = 0 if report is None else report.embedded
        return 0.0 if (indexed or embedded) else INDEX_IDLE_S

    def _chunk_pass(self, index: ChunkIndex) -> int:
        indexed = 0
        for _ in range(INDEX_BATCHES):
            done = index.index_missing_personal(self._ctx)
            indexed += done.indexed
            if done.indexed == 0:
                break
        # The memory index is derived and best effort; the embedding of the messages just chunked
        # never waits on it (`_sync_memory` keeps its own failures to itself).
        self._sync_memory(index)
        return indexed

    def _sync_memory(self, index: ChunkIndex) -> None:
        """Keep the `memory` corpus in step with the owner's facts, obligations and profile lines
        (D4.14b). Skipped while nothing changed since the last sync (the owner's context epoch
        moves on every write to the sources and the records); the index is derived data, so a
        failure here is logged without content and tried again on the next pass, never raised."""
        from pa.ops.onboarding import find_owner_entity  # local: onboarding imports this module

        try:
            with self.store.db.reader() as conn:
                row = conn.execute(
                    "SELECT epoch FROM context_versions WHERE owner_id = ?", (self._ctx.owner_id,)
                ).fetchone()
            epoch = 0 if row is None else int(row[0])
            if epoch == self._memory_epoch:
                return
            entity = find_owner_entity(self.store, self._ctx) or EntityId("no_owner_entity_yet")
            MemoryIndex(self.store, index, self._clock, owner_entity=entity).sync(self._ctx)
        except Exception as exc:  # derived data: whatever went wrong, the messages go on
            # The category or the type only: the message of a fault may hold a record's text.
            kind = exc.category.value if isinstance(exc, PaError) else type(exc).__name__
            _LOG.warning("memory index not synced (%s)", kind)
            return
        self._memory_epoch = epoch

    def _record_index_health(self, report: EmbedReport | None) -> None:
        if report is None or (report.complete and report.pending == 0):
            self.health.ok(INDEX_HEALTH)
        elif not report.available:
            self.health.note(
                INDEX_HEALTH,
                f"degraded, lexical only: no embedding model; {report.pending} chunks lack vectors",
            )
        else:
            self.health.note(
                INDEX_HEALTH,
                f"degraded until built: {report.pending} chunks lack vectors"
                + (f" ({report.skipped} skipped)" if report.skipped else ""),
            )

    # --- trusted web sites (D5.7) -------------------------------------------------------------

    async def _web_step(self) -> float:
        """Read the owner's trusted sites that are due, one after the other, and keep the reference
        corpus in step with them.

        What it may fetch is only the registered hosts under their registered prefixes (the
        crawler's scope); nothing here names an address. The crawl and the indexing need no model,
        so they run outside the model lock; the embedding of the new text is a GPU job and runs
        under it, after the owner's waiting question (`_owner_first`), in bounded rounds that each
        release the lock. A site that cannot be read is recorded as failed and tried again within
        the hour by the registry's own rule; a typed failure for one site never stops the others.
        Logs and health carry counts only."""
        web = _need(self._web)
        tick = float(self._settings.web_refresh_tick_s)
        if self.store.recovery.is_recovering():
            return tick  # like reminders and notices, held back during a recovery fence
        blocking = self._parts.blocking
        indexed = failed = 0
        with self._work():
            due = await blocking(lambda: web.registry.due(self._ctx, self._clock.now()))
            for site in due:
                if self._stopping:
                    break
                try:
                    report = await web.reference.refresh_site(self._ctx, site.host)
                except PaError as exc:
                    # Removed or changed while it was read: the registry already erased what the
                    # crawl wrote. The next tick sees the site as it is now.
                    _LOG.info("web refresh set aside (%s)", exc.category.value)
                    continue
                indexed += report.indexed
                failed += report.status is RefreshStatus.FAILED
            purged = await blocking(
                lambda: web.chunks.purge_expired(
                    self._ctx, self._clock.now(), corpus=Corpus.REFERENCE
                )
            )
        if indexed:
            await self._embed_reference()
        if failed:
            self.health.note(WEB_HEALTH, f"{failed} trusted site(s) could not be read this time")
        else:
            self.health.ok(WEB_HEALTH)
        if purged:
            _LOG.info("expired web pages purged: %d", purged)
        return tick

    async def _embed_reference(self) -> None:
        """Give the text a refresh wrote its vectors, under the model lock (one GPU job at a
        time). Without a dense lane (the lexical profile) there is nothing to embed."""
        dense = None if self._index is None else self._index.dense
        if dense is None:
            return
        for _ in range(WEB_EMBED_ROUNDS):
            await self._owner_first()
            async with self.model_lock:
                report = await self._parts.blocking(lambda: dense.embed_pending(self._ctx))
            self._record_index_health(report)
            if report.embedded == 0 or report.pending == 0:
                return

    # --- delivery ---------------------------------------------------------------------------

    async def _outbox_step(self) -> float:
        channel = _need(self._channel)
        store, ctx = self.store, self._ctx
        with self._work():
            report = await self._parts.blocking(
                lambda: deliver_due_reminders(
                    ctx,
                    store,
                    channel.adapter,
                    self._clock,
                    REMINDER_WORKER,
                    self._parts.quiet_hours,
                    data_dir=self._settings.data_dir,
                )
            )
            await self._parts.blocking(self._reconcile_unknown)
            # After the reminders: the one content-minimal notice for each new obligation.
            fresh = NewTaskReport()
            if self._parts.announce_new_tasks:
                fresh = await self._parts.blocking(
                    lambda: deliver_new_task_notices(
                        ctx,
                        store,
                        self._notice_adapter(channel),
                        self._clock,
                        data_dir=self._settings.data_dir,
                    )
                )
            # One notice per refused Google source and failure episode (D3.20b).
            await self._parts.blocking(
                lambda: deliver_consent_notice(
                    ctx, store, self._notice_adapter(channel), self._clock
                )
            )
            # Then what the owner approved: dispatched once through the Outbox, verified, and
            # the obligation closes only on its receipt.
            if self._parts.effect_adapters:
                sent = await self._parts.blocking(
                    lambda: dispatch_approved(
                        ctx, store, self._parts.effect_adapters, self._clock, self._settled_effects
                    )
                )
                # An approval that ran out before the pass reached it: say so once, never send.
                self._expired_to_tell = await self._parts.blocking(
                    lambda: deliver_expired_notices(
                        ctx,
                        store,
                        self._notice_adapter(channel),
                        self._clock,
                        (*self._expired_to_tell, *sent.expired),
                    )
                )
        # A confirmation notice holds a preview of a pending change and its clear token: once
        # its confirmation ended (or it expired) nothing needs them (D4.17a).
        await self._parts.blocking(
            lambda: ActionService(store).redact_ended_confirmation_notices(ctx, self._clock.now())
        )
        await self._note_calendar_health()
        if report.skipped_recovery:
            self.health.note("notices", "paused: the instance is in recovery")
        else:
            self.health.clear("notices")
        if fresh.failed:
            self._outbox_failed = "new-task notice delivery failed"
        elif report.failed:
            self._outbox_failed = "reminder delivery failed"
        elif fresh.delivered or report.delivered:
            self._outbox_failed = None
        hold = send_hold(self._notice_adapter(channel)) if report.held or fresh.held else None
        if self._outbox_failed is not None:
            self.health.fail("outbox", self._outbox_failed)
        elif report.verifier_failed:
            self.health.fail("outbox", "reminder delivery failed")
        elif hold is not None:
            # Waiting is not failing: say why nothing was sent (an outage, a flood wait, quiet
            # hours), in the channel's own fixed sentence.
            self.health.note("outbox", "waiting: " + hold)
        else:
            self.health.ok("outbox")
        return float(self._settings.run_outbox_tick_s)

    def _in_quiet_hours(self) -> bool:
        quiet = self._parts.quiet_hours
        return quiet is not None and quiet.contains(self._clock.now())

    def _notice_adapter(self, channel: OwnerChannelPort) -> OwnerChannelAdapter:
        """The channel as a notice that can wait sees it: held during quiet hours (D6.9). The
        unknown-outcome reconciliation and the owner's own replies use the plain adapter."""
        quiet = self._parts.quiet_hours
        if quiet is None:
            return channel.adapter
        return QuietHoursAdapter(channel.adapter, quiet, self._clock.now)

    async def _briefing_step(self) -> float:
        """The morning briefing and the Sunday review: at most one of each per local day, sent
        when due. A failed pass is looked at again next tick; the intent key keeps it to one."""
        deps, channel = _need(self._briefing), _need(self._channel)
        # A hosted model that is not taking calls does not stop the briefing: it goes out
        # composed by code, as it does after any model failure, and no call is made or counted.
        held = self._hold_for_model("briefing", deps.model)
        if held is None:
            self._model_open("briefing")
        with self._work():
            report = await deliver_briefing(
                self._ctx,
                self.store,
                channel.adapter,
                self._clock,
                quiet=self._parts.quiet_hours,
                daily=deps.daily,
                weekly=deps.weekly,
                model=None if held is not None else deps.model,
                model_lock=self.model_lock,
                blocking=self._parts.blocking,
            )
        if report.outcome is BriefingOutcome.FAILED:
            self.health.fail("briefing", "the briefing was not delivered")
        elif held is None:
            self.health.ok("briefing")  # while it waits, the note naming the reason stands
        if report.outcome in (BriefingOutcome.NOT_DUE, BriefingOutcome.DONE):
            # Nothing owed now: sleep to the next window instead of polling every minute, which
            # would double an idle supervisor's wake-ups (8 GB machine).
            now = self._clock.now()
            return max(
                BRIEFING_TICK_S,
                seconds_until_window(
                    now,
                    quiet=self._parts.quiet_hours,
                    daily=deps.daily,
                    weekly=deps.weekly,
                    cap_s=BRIEFING_IDLE_CAP_S,
                ),
            )
        if report.outcome is BriefingOutcome.EMPTY:
            return BRIEFING_EMPTY_TICK_S  # nothing to say yet; not worth a wake every minute
        return BRIEFING_TICK_S

    async def _honing_step(self) -> float:
        """Hone the approved workflows the recent runs point at, at most once a day each, then
        tell the owner of each new candidate once (Accept and Dismiss are the existing one-tap
        approval by payload hash). A candidate is never active. The labeller, when a drifted step
        needs it, runs under the model lock after a waiting question has gone first."""
        deps = _need(self._honing)
        channel = self._channel
        with self._work():
            report = await run_honing(
                self._ctx,
                self.store,
                self._clock,
                self._honing_state,
                model=deps.model,
                blocking=self._parts.blocking,
                model_lock=self.model_lock,
                before_model=self._owner_first,
                adapter=None if channel is None else self._notice_adapter(channel),
            )
        if report.proposed:
            log_activity("run", "workflow_candidates", count=len(report.proposed))
        if report.failed:
            self.health.note("honing", f"{report.failed} workflow(s) could not be re-labelled")
        else:
            self.health.ok("honing")
        return HONING_STEP_S

    async def _curator_step(self) -> float:
        """The daily sweep: retire approved workflows nobody ran, candidates nobody approved and
        fragments nothing uses. It only takes capability away, and refreshes workflow memory."""
        with self._work():
            report = await self._parts.blocking(
                lambda: run_curator(
                    self._ctx,
                    self.store,
                    self._clock,
                    memory=self.workflow_memory(
                        WorkflowStore(self.store, self._clock), dense=False
                    ),
                )
            )
        if report.archived:
            log_activity("run", "workflows_archived", count=len(report.archived))
        self.health.ok("curator")
        return CURATOR_STEP_S

    async def _note_calendar_health(self) -> None:
        """A standing, content-free line while calendar changes are off for an owner who has a
        calendar connected; gone again when a consent makes them work (D4.15)."""
        check = self._parts.calendar_health
        if check is None:
            return
        try:
            problem = await self._parts.blocking(check)
        except Exception:  # a health probe must never stop the outbox tick
            # A failed read says nothing new: keep what the board showed, never clear it to healthy.
            _LOG.info("calendar health could not be read")
            return
        if problem is None:
            self.health.clear("calendar")
        else:
            self.health.note("calendar", "changes are off; run john google consent")

    def _reconcile_unknown(self) -> None:
        """Ask the provider about actions left `unknown`. Never sends: `reconcile` only confirms
        from exactly one matching provider record, otherwise the action stays `unknown`. A
        still-unknown action is asked again later, with a doubling delay."""
        store, ctx = self.store, self._ctx
        adapters: dict[CapabilityId, EffectAdapter] = dict(self._parts.effect_adapters)
        if self._channel is not None:
            adapters.setdefault(CapabilityId.NOTIFY_OWNER, self._channel.adapter)
        now = self._clock.now()
        # Only what a lookup can resolve: a Telegram notice cannot be looked up and an erased
        # payload has nothing to compare, so neither may take a slot from a calendar write that
        # can be confirmed. They are counted apart for the owner (`UNCHECKABLE_ACTION_SQL`).
        with store.db.reader() as conn:
            found = conn.execute(
                "SELECT action_id, capability FROM actions WHERE owner_id = ? AND state = 'unknown'"  # noqa: S608 - fixed fragment
                f" AND NOT {UNCHECKABLE_ACTION_SQL} ORDER BY updated_at, action_id LIMIT 500",
                (ctx.owner_id,),
            ).fetchall()
        # The row asked least recently goes first: one that is still unknown moved its due time
        # forward when it was asked, so it cannot hold the front of the line.
        never = datetime.min.replace(tzinfo=UTC)
        rows = sorted(
            found,
            key=lambda row: (
                self._reconcile_at.get(str(row["action_id"]), (never, 0.0))[0],
                str(row["action_id"]),
            ),
        )
        asked = 0
        outbox = Outbox(store)
        for row in rows:
            action_id = str(row["action_id"])
            try:
                adapter = adapters.get(CapabilityId(row["capability"]))
            except ValueError:
                continue
            due = self._reconcile_at.get(action_id)
            if adapter is None or (due is not None and due[0] > now) or asked >= RECONCILE_BATCH:
                continue
            asked += 1
            try:
                result = outbox.reconcile(ctx, ActionId(action_id), adapter, now)
                confirmed = result.outcome is DispatchOutcome.CONFIRMED
            except PaError:
                confirmed = False
            if confirmed:
                self._reconcile_at.pop(action_id, None)
                # The write is now verified, so its task closes as after a confirmed dispatch.
                # The helper re-checks state, pinned revision and receipt; no task, no-op.
                with contextlib.suppress(PaError):
                    close_obligation_on_tap(ctx, store, ActionId(action_id), now)
            else:
                delay = RECONCILE_FIRST_DELAY_S if due is None else min(RECONCILE_CAP_S, due[1] * 2)
                self._reconcile_at[action_id] = (now + timedelta(seconds=delay), delay)

    # --- owner channel ----------------------------------------------------------------------

    async def _poller_step(self) -> float:
        if self._poll_stopped and not await self._reopen_channel():
            return CHANNEL_REOPEN_S
        channel = _need(self._channel)
        timeout = self._settings.run_telegram_poll_timeout_s
        try:
            if not self._prepared:
                with self._work():
                    await self._parts.blocking(channel.prepare)
                self._prepared = True
            started = self._clock.monotonic()
            with self._work():
                polled = await self._parts.blocking(lambda: channel.poll_once(timeout))
            if polled:
                self.wake_ask()  # a question may have been stored by this batch
                self.wake_model_work()  # a command (/accept, an edit) may have changed a task
        except PaError as exc:  # a TelegramApiError, or the wrong-bot check in `prepare`
            if exc.category is ErrorCategory.PERMISSION_DENIED:
                # A rejected token or the wrong bot does not recover by polling again. The rest
                # of `pa run` goes on and the owner sees why the channel is silent; every few
                # minutes the channel is opened again from the keyring, so a token the owner
                # fixed works without a restart.
                self.health.fail("owner_channel", "stopped: " + _detail(exc))
                if not self._poll_stopped:
                    log_activity("run", "channel_stopped")
                self._poll_stopped = True
                return CHANNEL_REOPEN_S
            if exc.category is ErrorCategory.RATE_LIMITED:
                self.health.fail("owner_channel", _detail(exc))
                retry_after = exc.retry_after if isinstance(exc, TelegramApiError) else None
                return min(float(retry_after or 5), BACKOFF_CAP_S)
            raise
        blocked = channel.blocked_note() if isinstance(channel, BlockedPort) else None
        if blocked is None:
            self.health.ok("owner_channel")
            self._channel_failing_logged = False
        else:
            self.health.fail("owner_channel", blocked)  # the poll works; delivery does not
        if isinstance(channel, PollCountsPort):
            self._note_poll_counts(channel.poll_counts())
        return max(0.0, self._parts.poll_gap_s - (self._clock.monotonic() - started))

    def _note_poll_counts(self, counts: Mapping[str, int]) -> None:
        """What the poller could not handle, as counts: updates that raised and updates dropped
        by reason. Silent drops (a voice message, another account) were visible nowhere."""
        errors = counts.get("errors", 0)
        dropped = {k: v for k, v in counts.items() if k != "errors" and v}
        if not errors and not dropped:
            self.health.clear(UPDATES_HEALTH)
            return
        reasons = ", ".join(f"{k} {v}" for k, v in sorted(dropped.items()))
        self.health.note(
            UPDATES_HEALTH,
            f"{errors} could not be handled, {sum(dropped.values())} dropped"
            + (f" ({reasons})" if reasons else "")
            + " since start",
        )

    async def _prune_step(self) -> float:
        """The periodic clean-up. It runs whether or not an owner channel exists: the channel
        only has receipts to prune, and the rest grows regardless. Source events and bodies are
        not pruned here (their retention is its own decision, AD-31)."""
        channel = self._channel
        if channel is not None:
            channel.prune_receipts(self._clock.now())
        with self._work():
            await self._parts.blocking(self._purge_observations)
            await self._parts.blocking(self._prune_sync_batches)
            await self._parts.blocking(self._expire_proposals)
        self.health.ok("prune")
        return self._settings.run_prune_interval_h * 3600.0

    def _expire_proposals(self) -> None:
        """Cancel suggestions nobody answered whose date is long past (D3.x). Bounded per pass
        and state-based; a fault is logged by class and tried again next period."""
        try:
            expired = expire_unanswered(self.store, self._ctx, self._clock.now())
        except Exception as exc:
            _LOG.warning("stale suggestions not expired (%s)", type(exc).__name__)
            return
        if expired:
            log_activity("tasks", "expired", count=expired)
            self.health.note(CLOSED_NOTE, closed_text(expired))

    def _prune_sync_batches(self) -> None:
        """Finished sync batches (a row per run, empty runs included) older than
        `SYNC_BATCH_KEEP`, keeping the newest of each connection and query. A fault is raised,
        so the failure shows in the health lines and the next try follows the loop's backoff."""
        removed = self.store.sync.prune_batches(self._ctx, self._clock.now() - SYNC_BATCH_KEEP)
        if removed:
            _LOG.info("old sync batches pruned: %d", removed)

    def _purge_observations(self) -> None:
        """Delete expired observations with their vectors. Reads never return an expired row, so
        this only frees space and erases text; it is derived data, so a fault is logged by class
        and tried again next period, never raised."""
        try:
            self.observation_cache().purge(self._ctx)
        except Exception as exc:
            kind = exc.category.value if isinstance(exc, PaError) else type(exc).__name__
            _LOG.warning("expired observations not purged (%s)", kind)

    # --- backups ----------------------------------------------------------------------------

    async def _backup_step(self) -> float:
        settings = self._settings
        dest = settings.data_dir / "backups"
        interval = timedelta(hours=settings.run_backup_interval_h)
        now = self._clock.now()
        last = _last_backup(dest)
        if last is not None and last + interval > now:
            return min((last + interval - now).total_seconds(), BACKUP_MAX_SLEEP_S)
        store = self.store
        with self._work():
            try:
                await self._parts.blocking(
                    lambda: create_backup(store, dest, now=now, keep=settings.run_backup_keep)
                )
            except (PaError, OSError, sqlite3.Error) as exc:
                # Shown, never fatal: the next try is an hour later, not the next day.
                self.health.fail("backup", _detail(exc))
                return BACKUP_RETRY.total_seconds()
        self.health.ok("backup")
        return min(interval.total_seconds(), BACKUP_MAX_SLEEP_S)


def _last_backup(folder: Path) -> datetime | None:
    found = list_backups(folder)
    if not found:
        return None
    try:
        return datetime.strptime(found[-1].stem, _BACKUP_STAMP).replace(tzinfo=UTC)
    except ValueError:
        return None


# --- signals ----------------------------------------------------------------------------------


def install_stop_signals(supervisor: Supervisor) -> Callable[[], None]:
    """Make SIGTERM (SIGHUP on POSIX, where a closed shell sends it; SIGBREAK on Windows) a
    graceful stop. Ctrl-C needs no handler: it
    cancels the main task, and `Supervisor.run` still gives work in flight its grace period.
    Returns a function that restores the previous handlers. Call it inside the running loop,
    from the main thread."""
    loop = asyncio.get_running_loop()
    names = ["SIGTERM", "SIGHUP", *(["SIGBREAK"] if sys.platform == "win32" else [])]
    previous: dict[signal.Signals, object] = {}

    def handler(signum: int, frame: object) -> None:
        loop.call_soon_threadsafe(supervisor.request_stop)

    for name in names:
        number = getattr(signal, name, None)
        if number is None:
            continue
        try:
            previous[number] = signal.signal(number, handler)
        except ValueError:  # not the main thread: the stop must come from request_stop
            return lambda: None

    def restore() -> None:
        for number, old in previous.items():
            signal.signal(number, old)  # pyright: ignore[reportArgumentType] - what signal() returned

    return restore


# --- `pa sync --now` --------------------------------------------------------------------------


async def sync_now(
    settings: Settings,
    parts: RuntimeParts,
    owner: OwnerId,
    connection_id: ConnectionId,
    emit: Callable[[str], None],
    *,
    db_path: Path | None = None,
) -> int:
    """One sync pass in the foreground. Refused while `pa run` (or a restore) holds the lock."""
    path = db_path if db_path is not None else database_path(settings)
    ctx = issue_trusted_context(owner, TrustedChannel.CLI, settings.mode)
    try:
        with ExitStack() as stack:
            store, _, _ = open_runtime_store(settings, parts, path, stack, parts.clock.now())
            connection = store.connections.get_connection(ctx, connection_id)
            if (
                connection is None
                or connection.state is not ConnectionState.ACTIVE
                or is_non_sync_provider(connection.provider)
            ):
                # The control channel answers like an unknown connection: it is not a source.
                emit("invalid_input: the connection is unknown or not active")
                return 1
            adapter = parts.registry.build(connection)
            if adapter is None:
                emit(f"no adapter is configured for provider {connection.provider}")
                return 1
            runner = SyncRunner(store.sync, store.jobs, rng=parts.rng)
            receipt = await runner.run_once(ctx, adapter, connection_id, parts.clock.now())
    except InstanceBusy:
        emit(RUN_ACTIVE_MESSAGE)
        return 1
    except PaError as exc:
        emit(f"{exc.category.value}: {exc.failure.message}")
        return 1
    except OSError as exc:
        emit(f"sync: the file operation failed ({type(exc).__name__})")
        return 1
    if receipt is None:
        emit("synced: the batch continues; run again or let john run finish it")
    else:
        emit(
            f"synced: {receipt.events_new} new, {receipt.events_duplicate} duplicate, "
            f"{receipt.quarantined_count} quarantined; cursor version {receipt.cursor.version}"
        )
    return 0

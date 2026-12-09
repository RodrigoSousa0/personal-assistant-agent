"""Command-line entry point: `john` (John AI) and `pa`, one entry.

The program name only changes the banner and the hints. `john` alone opens the session; every `pa`
verb works under both names with the same behaviour (see `pa.cli.program`)."""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import os
import platform
import subprocess
import sys
import tempfile
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import anyio
import httpx
from pydantic import ValidationError

from pa import __version__
from pa.browser.sites import BrowserSites, fixture_browsers
from pa.channel.cli import CLI_VERBS, add_owner_subcommands, run_owner_cli
from pa.channel.confirmations import calendar_writers
from pa.channel.owner_router import (
    InMemorySeenMessages,
    OwnerChannelConfig,
    OwnerRouter,
    SourceContent,
)
from pa.channel.telegram import (
    TOKEN_KEY,
    TelegramEnvironment,
    add_telegram_subcommands,
    conversation_services,
    load_binding,
    minimal_replies_setting,
    open_telegram_channel,
    run_telegram_command,
    telegram_connection_id,
    tools_service,
)
from pa.channel.tools_commands import ToolsService
from pa.cli.main import add_global_flags
from pa.cli.parser import ProgramParser
from pa.cli.program import (
    SCREEN_OWNER_VERBS,
    ProgramSeams,
    add_john_commands,
    detect_prog,
    first_run_for,
    invalid_settings_line,
    load_settings,
    run_bare_session,
    run_onboard_command,
    run_program_command,
)
from pa.connectors.fixture_chat import load_fixture, normalise
from pa.connectors.gmail import GMAIL_PROVIDER
from pa.connectors.gmail_filter import gmail_dir
from pa.connectors.neonize_bridge import WhatsAppBridgeSupplier, whatsapp_dir
from pa.connectors.whatsapp import WHATSAPP_PROVIDER, ChatBridge, ChatExclusions
from pa.core.clock import Clock, ModelReplayClock, SystemClock, VirtualClock
from pa.core.ids import ConnectionId, OwnerId
from pa.core.models import (
    LOCAL_OWNER_CONNECTION_ID,
    Connection,
    ConnectionState,
    JobKind,
    JobState,
    OwnerCommand,
    RuntimeMode,
    TrustedChannel,
    WindowLimits,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.retention import BodyRule
from pa.db.runs import RunRepository
from pa.db.store import Store, open_store
from pa.db.windows import WindowRepository
from pa.ingest.chat_gate import ChatAccess, ChatGate
from pa.ingest.publication import FactPublishingLinker, seed_fixture_owner
from pa.memory.chunk_index import ChunkIndex, HybridEvidenceRetriever
from pa.memory.dense import DenseIndex, Embedder, OllamaEmbedder
from pa.memory.memory_index import MemoryIndex
from pa.memory.retrieval import EvidenceRetriever
from pa.obligations.service import ObligationService
from pa.ops.config import ModelProvider, RetrievalProfile, Settings
from pa.ops.doctor import (
    REQUEST_TIMEOUT_S,
    Status,
    check_ollama_host,
)
from pa.ops.fixture import fixture_replay_lock
from pa.ops.install import owner_command
from pa.ops.logging import configure_logging
from pa.ops.onboard import (
    add_onboard_subcommand,
    earlier_next_action,
)
from pa.ops.onboarding import (
    ProductionLinker,
    add_onboarding_subcommands,
    owner_handles,
    run_onboarding_command,
)
from pa.ops.paths import (
    RUN_ACTIVE_MESSAGE,
    RUN_BUSY_MESSAGE,
    InstanceBusy,
    database_path,
    env_search_paths,
)
from pa.ops.probes import (
    context_compare_probe,
    context_probe,
    embeddings_probe,
    runtime_probe,
    thinking_probe,
    tokens_probe,
    tools_probe,
    vision_probe,
    workload_probe,
    write_report,
)
from pa.ops.recovery import HoldScope
from pa.ops.run_status import lock_is_held, pid_alive
from pa.ops.secrets import SecretStore, open_windows_secret_store
from pa.ops.sources import (
    GoogleApis,
    HttpGoogleApis,
    SourceRegistry,
    StoreHolder,
    register_real_sources,
)
from pa.ops.storage import StorageGuard
from pa.web.cli import add_sources_subcommands, run_sources_command
from pa.web.commands import SitesService
from pa.web.fetch import Fetcher, HttpxFetcher
from pa.web.search import build_web_search, web_search_state
from pa.web.wiring import WebServices, build_sites_service, build_web_services
from pa.workflows.approval import add_workflow_subcommands, run_workflow_command

if TYPE_CHECKING:  # the names `_load_runtime` provides, for the type checker
    from pydantic_ai.models import Model

    from pa.agents.ask_memory import AskRetrieval
    from pa.agents.ask_reference import ReferenceReader
    from pa.agents.ask_sources import SourceStatusReader
    from pa.agents.chat_context import ChatContextReader
    from pa.agents.chat_mcp import skill_lines
    from pa.agents.chat_tools import CalendarPort
    from pa.agents.chat_web import capability_gaps, skills_view
    from pa.agents.llm import build_agent_model
    from pa.agents.shipped_skills import shipped_skills
    from pa.appserver.auth import Sessions
    from pa.channel.held_changes import ConfirmationDesk
    from pa.channel.skill_confirm import SkillUndos
    from pa.connectors.calendar_write import LiveCalendarAdapter
    from pa.ingest.digest import digest_prompt_version
    from pa.ingest.triage_job import process_triage_jobs
    from pa.mcp_client.service import McpService
    from pa.memory.notes import OwnerNotes
    from pa.ops.ask_compose import ChatParts, john_md_reader
    from pa.ops.awf_wiring import WiredWorkflows, wire_action_workflows
    from pa.ops.move_planner import lazy_calendar_move_planner
    from pa.ops.runtime import (
        AskDeps,
        BriefingDeps,
        HoningDeps,
        PrepareDeps,
        RetentionDeps,
        RuntimeParts,
        Supervisor,
        TriageDeps,
        install_stop_signals,
        sync_now,
    )
    from pa.skills.registry import SkillRegistry
    from pa.workflows.research import ResearchSetup

# The model libraries take seconds to import, and `--version`, `--help`, `status`, `tasks` and `why`
# never use them. Each name below is imported on first use: by the function that needs it (through
# `_load_runtime`) or by attribute access on this module (`app.process_triage_jobs`). A value that
# a test already put on the module is kept.
_LAZY: dict[str, tuple[str, str]] = {
    "Model": ("pydantic_ai.models", "Model"),
    "OllamaModel": ("pydantic_ai.models.ollama", "OllamaModel"),
    "Retriever": ("pa.agents.evidence", "Retriever"),
    "AskRetrieval": ("pa.agents.ask_memory", "AskRetrieval"),
    "ReferenceReader": ("pa.agents.ask_reference", "ReferenceReader"),
    "SourceStatusReader": ("pa.agents.ask_sources", "SourceStatusReader"),
    "ChatContextReader": ("pa.agents.chat_context", "ChatContextReader"),
    "skills_view": ("pa.agents.chat_web", "skills_view"),
    "capability_gaps": ("pa.agents.chat_web", "capability_gaps"),
    "skill_lines": ("pa.agents.chat_mcp", "skill_lines"),
    "McpService": ("pa.mcp_client.service", "McpService"),
    "OwnerNotes": ("pa.memory.notes", "OwnerNotes"),
    "SkillRegistry": ("pa.skills.registry", "SkillRegistry"),
    "SkillUndos": ("pa.channel.skill_confirm", "SkillUndos"),
    "wire_action_workflows": ("pa.ops.awf_wiring", "wire_action_workflows"),
    "ConfirmationDesk": ("pa.channel.held_changes", "ConfirmationDesk"),
    "ChatParts": ("pa.ops.ask_compose", "ChatParts"),
    "john_md_reader": ("pa.ops.ask_compose", "john_md_reader"),
    "build_agent_model": ("pa.agents.llm", "build_agent_model"),
    "digest_prompt_version": ("pa.ingest.digest", "digest_prompt_version"),
    "RetentionDeps": ("pa.ops.runtime", "RetentionDeps"),
    "shipped_skills": ("pa.agents.shipped_skills", "shipped_skills"),
    "process_triage_jobs": ("pa.ingest.triage_job", "process_triage_jobs"),
    "lazy_calendar_move_planner": ("pa.ops.move_planner", "lazy_calendar_move_planner"),
    "AskDeps": ("pa.ops.runtime", "AskDeps"),
    "BriefingDeps": ("pa.ops.runtime", "BriefingDeps"),
    "HoningDeps": ("pa.ops.runtime", "HoningDeps"),
    "LiveCalendarAdapter": ("pa.connectors.calendar_write", "LiveCalendarAdapter"),
    "PrepareDeps": ("pa.ops.runtime", "PrepareDeps"),
    "RuntimeParts": ("pa.ops.runtime", "RuntimeParts"),
    "Supervisor": ("pa.ops.runtime", "Supervisor"),
    "TriageDeps": ("pa.ops.runtime", "TriageDeps"),
    "install_stop_signals": ("pa.ops.runtime", "install_stop_signals"),
    "sync_now": ("pa.ops.runtime", "sync_now"),
}


def _load_runtime() -> None:
    namespace = globals()
    for name, (module, attribute) in _LAZY.items():
        if name not in namespace:
            namespace[name] = getattr(importlib.import_module(module), attribute)


def __getattr__(name: str) -> object:
    if name in _LAZY:
        _load_runtime()
        return globals()[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


NOTE_OPEN_FENCES = (
    ". The database must already exist. Opening a copied or restored database, including"
    " through status, enters the recovery fence; that is intended."
)
PROBES = (
    "runtime",
    "context",
    "thinking",
    "workload",
    "vision",
    "contexts",
    "embeddings",
    "tokens",
    "tools",
)
LIVE_PROBES = ("gmail", "calendar")  # owner-present, read-only (D1.4); no model involved
WHATSAPP_PROBE = "whatsapp"  # owner-present, read-only; runs the Neonize bridge (D1.4)
# Owner-run, billable: one synthetic request per role to the real Claude API (D1.7d). Unlike the
# other probes it runs on the hosted provider and refuses the default one.
CLAUDE_PROBE = "claude"


def build_parser(prog: str = "pa") -> argparse.ArgumentParser:
    description = "John AI" if prog == "john" else "Personal Assistant Agent"
    parser = ProgramParser(prog=prog, description=description)
    version = (
        f"John AI {__version__} (Python {platform.python_version()})"
        if prog == "john"
        else f"%(prog)s {__version__}"
    )
    parser.add_argument("--version", action="version", version=version)
    add_global_flags(parser)
    # Bare `pa` guides, `john` opens the session. `<command>` replaces argparse's brace list.
    commands: argparse._SubParsersAction[argparse.ArgumentParser] = parser.add_subparsers(
        dest="command", metavar="<command>"
    )  # type: ignore[assignment]  # the verbs' parsers are ProgramParsers, which are ArgumentParsers

    doctor = commands.add_parser("doctor", help="check this computer")
    doctor.add_argument(
        "--load",
        action="store_true",
        help="load the agent model and check its running context and GPU placement",
    )
    doctor.add_argument(
        "--fix",
        action="store_true",
        help="rebuild a drifted full-text index (refused while john run is active)",
    )
    doctor.add_argument(
        "--reset-calibration",
        action="store_true",
        help="forget what the token estimator learned and go back to its starting weights",
    )

    probe = commands.add_parser(
        "probe",
        help="measure the runtime or the local model; `claude` checks the Claude API (asks first)",
    )
    probe.add_argument("name", choices=(*PROBES, *LIVE_PROBES, WHATSAPP_PROBE, CLAUDE_PROBE))
    probe.add_argument("--out", type=Path, help="write the JSON report into this directory")
    probe.add_argument(
        "--apply-calibration",
        action="store_true",
        help="tokens probe: keep the suggested factors as the token estimator's calibration",
    )
    probe.add_argument(
        "--runs", type=int, default=3, help="runs per setting (thinking and tools probes)"
    )
    probe.add_argument("--minutes", type=float, default=30.0, help="duration of the workload probe")
    probe.add_argument(
        "--model", help="Ollama model for the vision (default: agent) or embeddings probe"
    )
    probe.add_argument("--model-4k", help="the 4k-context model of the contexts probe")
    probe.add_argument("--model-8k", help="the 8k-context model of the contexts probe")

    # `eval` is dispatched in `main` before this parser runs (the harness owns the rest of the
    # line); it is registered so the verb is listed, checked and completed like any other.
    evaluation = commands.add_parser(
        "eval", help="run the evaluation harness (developers)", add_help=False
    )
    evaluation.add_argument("eval_args", nargs=argparse.REMAINDER, metavar="<command> ...")

    google = commands.add_parser("google", help="Google sign-in for the read-only probes")
    google_commands = google.add_subparsers(dest="google_command", required=True)
    import_client = google_commands.add_parser(
        "import-client", help="store a downloaded desktop OAuth client in the keyring"
    )
    import_client.add_argument("path", type=Path, help="path to the downloaded client JSON")
    consent = google_commands.add_parser(
        "consent", help="consent to read-only Gmail and Calendar access"
    )
    consent.add_argument(
        "--db",
        type=Path,
        help="SQLite file whose Google connections the account must match (with --owner)",
    )
    consent.add_argument("--owner", help="owner ID of those connections (with --db)")
    consent.add_argument(
        "--replace-recorded-account",
        action="store_true",
        help="consent as another account when every connection of the recorded one is "
        "forgotten in --db (otherwise a different account is refused)",
    )

    whatsapp = commands.add_parser("whatsapp", help="link the spare test number")
    whatsapp_commands = whatsapp.add_subparsers(dest="whatsapp_command", required=True)
    pair = whatsapp_commands.add_parser("pair", help="show the pairing QR and link this device")
    pair.add_argument("--timeout-seconds", type=float, default=240.0, help="how long to wait")
    pair.add_argument(
        "--linger-seconds", type=float, default=60.0, help="stay up to receive the history sync"
    )

    recovery = commands.add_parser(
        "recovery", help="review a restored or copied database and release its holds"
    )
    recovery_commands = recovery.add_subparsers(dest="recovery_command", required=True)
    for name, text in (
        ("status", "show the recovery state and the open holds"),
        ("release", "release the hold on one obligation or connection"),
    ):
        sub = recovery_commands.add_parser(name, help=text + NOTE_OPEN_FENCES)
        sub.add_argument("--db", type=Path, required=True, help="SQLite file to review")
        sub.add_argument("--owner", required=True, help="owner ID the holds belong to")
        if name == "release":
            sub.add_argument("scope", choices=[scope.value for scope in HoldScope])
            sub.add_argument("scope_id", help="obligation or connection ID to release")

    backup = commands.add_parser("backup", help="back up, verify and restore the database")
    backup_commands = backup.add_subparsers(dest="backup_command", required=True)
    backup_create = backup_commands.add_parser("create", help="snapshot the database")
    backup_create.add_argument("--db", type=Path, required=True, help="SQLite file to back up")
    backup_create.add_argument(
        "--dest", type=Path, help="backup folder outside the repository (default: data_dir/backups)"
    )
    backup_create.add_argument("--keep", type=int, default=7, help="backups to keep (default 7)")
    backup_verify = backup_commands.add_parser("verify", help="check a backup's hash and integrity")
    backup_verify.add_argument("backup", type=Path, help="the backup .db file")
    backup_verify.add_argument(
        "--accept-unauthenticated",
        action="store_true",
        help="accept a sidecar that cannot be authenticated (older format, no key, or no MAC)",
    )
    backup_restore = backup_commands.add_parser(
        "restore", help="replace the database with a backup and enter recovery"
    )
    backup_restore.add_argument("backup", type=Path, help="the backup .db file")
    backup_restore.add_argument("--db", type=Path, required=True, help="SQLite file to replace")
    backup_restore.add_argument(
        "--accept-lost-protection",
        action="store_true",
        help="restore even though the deletion manifest key was lost: erased text may return",
    )
    backup_restore.add_argument(
        "--accept-unauthenticated",
        action="store_true",
        help="accept a sidecar that cannot be authenticated (older format, replaced key, no MAC)",
    )

    run = commands.add_parser(
        "run",
        help="start John AI: sync, triage, reminders, Telegram, backups",
        description="One long-running process that holds the instance lock for its database.",
    )
    run.add_argument("--db", type=Path, help="SQLite file (default: from PA_DATA_DIR and PA_MODE)")
    run.add_argument("--owner", help="owner ID (default: PA_RUN_OWNER)")
    sync = commands.add_parser(
        "sync",
        help="run one sync pass for a connection in the foreground",
        description="Refused while `john run` is running; it syncs on its own.",
    )
    sync.add_argument("--now", action="store_true", required=True, help="run the pass now")
    sync.add_argument("connection", help="connection ID")
    sync.add_argument("--db", type=Path, help="SQLite file (default: from PA_DATA_DIR and PA_MODE)")
    sync.add_argument("--owner", help="owner ID (default: PA_RUN_OWNER)")

    app_command = commands.add_parser(
        "app",
        help="open the John AI app (needs john run)",
        description="Opens the John AI app, signed in with a one-time link. It works only while "
        "`john run` is running; it never starts John AI itself.",
    )
    app_command.add_argument(
        "--no-open", action="store_true", help="print the sign-in link instead of opening a window"
    )
    app_command.add_argument(
        "--json",
        action="store_true",
        help="print the sign-in link as one JSON document, for the desktop app",
    )
    app_command.add_argument(
        "--db", type=Path, help="SQLite file (default: from PA_DATA_DIR and PA_MODE)"
    )

    add_owner_subcommands(commands)
    add_telegram_subcommands(commands)
    add_onboarding_subcommands(commands)
    add_onboard_subcommand(commands)
    add_workflow_subcommands(commands)
    add_john_commands(commands)
    add_sources_subcommands(commands)

    fixture = commands.add_parser("fixture", help="synthetic fixtures (fixture mode only)")
    fixture_commands = fixture.add_subparsers(dest="fixture_command", required=True)
    d4 = fixture_commands.add_parser("d4", help="verify D4 with a CPU-only synthetic demonstration")
    d4.add_argument("--db", type=Path, help="new SQLite file (default: a fresh temporary folder)")
    d5 = fixture_commands.add_parser("d5", help="verify D5 with CPU-only specialist/MCP workflows")
    d5.add_argument("--db", type=Path, help="new SQLite file (default: a fresh temporary folder)")
    for gate, text in (
        ("g1", "replay gate G1: source to obligation, next step and owner notice (fakes)"),
        ("g2", "replay gate G2: schedule change and deadline with approval and readback (fakes)"),
    ):
        replay = fixture_commands.add_parser(gate, help=text)
        replay.add_argument(
            "--db", type=Path, help="new SQLite file (default: a fresh temporary folder)"
        )
    run = fixture_commands.add_parser("run", help="load the Christmas chat into a database")
    run.add_argument("--db", type=Path, help="SQLite file to use (default: a temp-folder file)")
    run.add_argument("--triage", action="store_true", help="triage with the local model")
    run.add_argument("--cancel", action="store_true", help="include the synthetic cancellation")
    # Every verb takes the look flags after it too (`john skills --ascii`, not only
    # `john --ascii skills`); a verb that already has one keeps its own.
    for verb in commands.choices.values():
        add_global_flags(verb, suppress=True)
    return parser


FIXTURE_OWNER = OwnerId("owner_fixture")
FIXTURE_CHAT = Path(__file__).resolve().parents[2] / "sim" / "fixtures" / "chat" / "christmas.json"
FIXTURE_CANCEL = FIXTURE_CHAT.with_name("christmas-cancel.json")


def _fixture_db_path(given: Path | None) -> Path:
    """Never the real runtime data folder: `PA_DATA_DIR` (a dev folder) or a new temp folder."""
    if given is not None:
        return given
    folder = os.environ.get("PA_DATA_DIR")
    # A fresh temp folder each run, so a file left by an older schema is never reused.
    base = Path(folder) if folder else Path(tempfile.mkdtemp(prefix="pa-fixture-"))
    base.mkdir(parents=True, exist_ok=True)
    return base / "pa-fixture-chat.db"


def run_fixture(
    db_path: Path,
    *,
    fixture_path: Path = FIXTURE_CHAT,
    clock: VirtualClock | None = None,
) -> None:
    """Fixture mode: route and store the Christmas chat, close its window, print the IDs.

    No model is called. Every ID is derived from the fixture, so a second run finds the same
    rows and creates nothing. Message text is never printed.
    """
    ctx = issue_trusted_context(FIXTURE_OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    fixture = load_fixture(fixture_path)
    messages = list(fixture.messages())
    clock = clock or VirtualClock(messages[0].sent_at)
    limits = WindowLimits()
    router = OwnerRouter(
        OwnerChannelConfig(
            FIXTURE_OWNER, fixture.owner_handle, fixture.control_chat_id, fixture.connection_id
        ),
        InMemorySeenMessages(),
        clock,
    )
    with open_store(db_path) as store:
        connection = store.connections.get_connection(ctx, fixture.connection_id)
        if connection is None:
            connection = Connection(
                connection_id=fixture.connection_id,
                owner_id=FIXTURE_OWNER,
                provider=fixture.provider,
                provider_principal=fixture.owner_handle,
                state=ConnectionState.ACTIVE,
                generation=1,
            )
            store.connections.register_connection(ctx, connection, clock.now())

        for message in messages:
            clock.set_wall(max(clock.now(), message.sent_at))  # observed on arrival
            try:
                routed = router.route(message)
            except PaError as exc:
                print(f"rejected: {exc.category.value}")
                continue
            if isinstance(routed, OwnerCommand):
                print(f"owner command {routed.kind.value} (recognised, not executed here)")
            elif isinstance(routed, SourceContent) and message.chat_id in fixture.selected_chat_ids:
                event, body = normalise(message, connection, clock.now())
                store.events.record_source_event(ctx, event, body)

        windows = WindowRepository(store.db)
        store.jobs.materialize_jobs(ctx, clock.now())
        windows.process_event_jobs(
            ctx, store.jobs, "fixture_worker", clock.now(), timedelta(minutes=1), limits
        )
        clock.advance(timedelta(milliseconds=limits.quiet_ms + 1_000))
        windows.close_due_windows(ctx, clock.now(), limits)

        events = store.events.list_events(ctx)
        provider_of = {e.event_id: e for e in events}
        print("events:")
        for event in events:
            print(
                f"  {event.event_id} {event.resource_id} {event.provider_id} rev {event.revision}"
            )
        for window in windows.list_windows(ctx):
            reason = window.close_reason.value if window.close_reason else "-"
            print(f"window {window.window_id} {window.state.value} ({reason}) {window.resource_id}")
            for position, event_id in enumerate(window.event_ids, start=1):
                print(f"  {position}. {event_id} {provider_of[event_id].provider_id}")
        for job in store.jobs.list_jobs(ctx):
            if job.kind is JobKind.TRIAGE_WINDOW:
                print(f"triage job {job.job_id} {job.kind.value} {job.state.value}")


def _build_model(settings: Settings, clock: Clock) -> Model:
    """The agent model, built as the provider setting says. A hosted start with no usable key is
    not a failed start (D1.7e): the model that comes back waits (`no_key`) and builds the real one
    once a key is stored, looking at most once a minute. Any other refusal of the builder (a Claude
    model the class cannot run) is the owner's configuration to fix and stops the start."""
    try:
        return build_agent_model(settings)
    except PaError as exc:
        if (
            settings.model_provider is not ModelProvider.ANTHROPIC
            or exc.category is not ErrorCategory.PERMISSION_DENIED
        ):
            raise
    from pa.agents.hosted_wait import LateHostedModel

    return LateHostedModel(lambda: build_agent_model(settings), clock, settings.claude_model)


async def _close_model(model: Model) -> None:
    """Close the client of the local or the hosted agent model (AD-34)."""
    from pa.agents.llm import close_agent_model

    await close_agent_model(model)


async def _run_owned_fixture_triage(
    db_path: Path, settings: Settings, *, fixture_path: Path
) -> bool:
    _load_runtime()
    # A fixture run replays synthetic sources on the local model and never builds the hosted one,
    # whatever `PA_MODEL_PROVIDER` says (AD-34 section 5).
    model = build_agent_model(settings.model_copy(update={"model_provider": ModelProvider.OLLAMA}))
    try:
        return await run_fixture_triage(db_path, model, fixture_path=fixture_path)
    finally:
        await _close_model(model)


async def run_fixture_triage(
    db_path: Path, model: Model, *, fixture_path: Path = FIXTURE_CHAT
) -> bool:
    """Replay known synthetic sources through the real services; print metadata only.

    Wall time follows the fixture, while active inference spends real monotonic time.
    Completed jobs and persisted outputs make repeat runs independent of model availability.
    """
    _load_runtime()
    with fixture_replay_lock(db_path) as locked_path:
        return await _run_fixture_triage(locked_path, model, fixture_path=fixture_path)


async def _run_fixture_triage(db_path: Path, model: Model, *, fixture_path: Path) -> bool:
    _load_runtime()
    fixture = load_fixture(fixture_path)
    first = next(fixture.messages())
    clock = ModelReplayClock(first.sent_at)
    run_fixture(db_path, fixture_path=fixture_path, clock=clock)
    ctx = issue_trusted_context(FIXTURE_OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    with open_store(db_path) as store:
        leases = [
            job
            for job in store.jobs.list_jobs(ctx)
            if job.kind is JobKind.TRIAGE_WINDOW and job.state is JobState.LEASED
        ]
        if any(job.lease_owner != "fixture_triage" for job in leases):
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE, "another worker holds fixture triage jobs"
            )
        # Exclusive process admission proves an earlier fixture worker has exited. Advance
        # only this synthetic clock; normal workers' leases and budgets stay unchanged.
        clock.set_wall(max([clock.now(), *(job.lease_until for job in leases if job.lease_until)]))
        service = ObligationService(store)
        seed_fixture_owner(store, clock, ctx, fixture.connection_id, fixture.owner_handle)
        publisher = FactPublishingLinker(store, clock, fixture.owner_handle)
        await process_triage_jobs(
            ctx,
            store,
            model,
            publisher,
            {fixture.owner_handle},
            clock,
            "fixture_triage",
            timedelta(minutes=3),
        )
        for recorded in RunRepository(store.db).list_runs(ctx):
            outcome = recorded.outcome
            failure = outcome.failure.category.value if outcome.failure else "none"
            print(
                f"run {outcome.run_id} {outcome.status.value} calls={outcome.model_calls} "
                f"input={outcome.input_tokens} output={outcome.output_tokens} failure={failure}"
            )
        for obligation in service.list_obligations(ctx):
            print(
                f"obligation {obligation.obligation_id} {obligation.state.value} "
                f"tentative={obligation.tentative} uncertain={obligation.due.uncertain} "
                f"closure={obligation.closure.value}"
            )
        jobs = store.jobs.list_jobs(ctx)
        for job in jobs:
            if job.kind is JobKind.OBLIGATION_REMINDER:
                print(f"reminder {job.job_id} {job.state.value}")
        if any(
            r.outcome.failure and r.outcome.failure.category is ErrorCategory.SOURCE_UNAVAILABLE
            for r in RunRepository(store.db).list_runs(ctx)
        ):
            print("The local model did not answer. Start Ollama, then run `john doctor --load`.")
        return all(
            job.state is JobState.SUCCEEDED for job in jobs if job.kind is JobKind.TRIAGE_WINDOW
        )


def _probe(settings: Settings, args: argparse.Namespace) -> dict[str, object]:
    # trust_env=False like every other client here: a proxy variable (or the Windows proxy
    # setting) must not carry a request meant for the loopback Ollama to another host.
    with httpx.Client(
        base_url=settings.ollama_url, timeout=REQUEST_TIMEOUT_S, trust_env=False
    ) as client:
        match args.name:
            case "workload":
                return workload_probe(client, settings, minutes=args.minutes)
            case "runtime":
                return runtime_probe(client, settings)
            case "context":
                return context_probe(client, settings)
            case "vision":
                return vision_probe(client, settings, model=args.model)
            case "contexts":
                return context_compare_probe(
                    client, settings, model_4k=args.model_4k, model_8k=args.model_8k
                )
            case "embeddings":
                return embeddings_probe(client, settings, model=args.model)
            case "tokens":
                return tokens_probe(client, settings)
            case "tools":
                return tools_probe(client, settings, runs=args.runs)
            case _:
                return thinking_probe(client, settings, runs=args.runs)


def run_recovery(args: argparse.Namespace) -> int:
    """`pa recovery status|release`: the owner's CLI is the only release channel. Prints IDs and
    counts only, never message text."""
    ctx = issue_trusted_context(OwnerId(args.owner), TrustedChannel.CLI, RuntimeMode.FIXTURE)
    if not args.db.is_file():
        print("recovery: no database at that path; nothing was created")  # never creates one
        return 1
    try:
        with open_store(args.db) as store:
            if args.recovery_command == "release":
                result = store.recovery.release(
                    ctx, HoldScope(args.scope), args.scope_id, datetime.now(UTC)
                )
                print(f"released {result.released} hold(s); instance is {result.state.value}")
                return 0
            status = store.recovery.status(ctx)
            reason = status.reason.value if status.reason else "-"
            print(f"state {status.state.value} reason {reason} generation {status.generation}")
            print(
                f"holds open {status.holds_open} released {status.holds_released}; "
                f"approvals expired {status.approvals_expired}; actions held "
                f"{status.actions_held}; leases cleared {status.leases_cleared}; "
                f"notices skipped {status.notices_skipped}"
            )
            for hold in store.recovery.open_holds(ctx):
                print(f"  hold {hold.scope.value} {hold.scope_id} generation {hold.generation}")
            return 0
    except PaError as exc:
        from pa.channel.commands import owner_sentence  # lazy: the chat side is heavy

        print(owner_sentence(exc) or f"{exc.category.value}: {exc.failure.message}")
        return 1
    except OSError:
        # The identity file could not be read or written; the message never carries a path.
        print("recovery: the instance identity file could not be read or written")
        return 1


@dataclass(slots=True)
class RuntimeSeams:
    """What a test replaces in the real wiring of `pa run`. Every default is the real thing: the
    Credential Manager, the Google HTTP clients, the paired Telegram bot, the local model, the
    system clock and the production storage checks."""

    secrets: SecretStore | None = None
    google: GoogleApis | None = None
    telegram: TelegramEnvironment | None = None
    model: Callable[[], Model] | None = None
    whatsapp_bridge: Callable[[], ChatBridge | None] | None = None
    clock: Clock | None = None
    guard: StorageGuard | None = None
    embedder: Callable[[], Embedder] | None = None
    # Flight research for the owner's travel tasks (D5.6f, D6.8). None: the application's own
    # choice, which is the synthetic fixture sites in fixture mode, and in personal mode nothing
    # unless the owner switched research on (`PA_RESEARCH_ENABLED`, the standing consent to read
    # a travel site). The sites are always the repository's synthetic ones: no live site is
    # admitted.
    research: ResearchSetup | None = None
    # What the trusted-site refresh reads with (D5.7). None: the real httpx fetcher in personal
    # mode, and no refresh at all in fixture mode, which never reads the live web.
    web_fetcher: Fetcher | None = None
    # The calendar the chat agent reads and writes and a confirmed change is sent through. None:
    # the real Google adapter in personal mode and no calendar writer in fixture mode. A test hands
    # in the fake calendar, which is the one way to have a writer in fixture mode.
    calendar: CalendarPort | None = None
    # Digest chat windows and drop processed message text (D3.21, AD-31). None: on in personal
    # mode, off in fixture mode; a test that exercises retention sets True.
    retention: bool | None = None


def _chat_gate(exclusions: ChatExclusions) -> ChatGate:
    """Triage and the digest ask this before they read a WhatsApp window: a chat the owner
    excluded is not processed even when its text was staged before, and an exclusion file that
    cannot be read fails closed (the window waits). Other providers are always open."""

    def gate(provider: str, resource_id: str) -> ChatAccess:
        if provider != WHATSAPP_PROVIDER:
            return ChatAccess.OPEN
        state = exclusions.read()
        if not state.readable:
            return ChatAccess.UNKNOWN
        return ChatAccess.EXCLUDED if resource_id in state.chats else ChatAccess.OPEN

    return gate


def _research_setup(settings: Settings, clock: Clock, seams: RuntimeSeams) -> ResearchSetup | None:
    """The flight research the process runs, or None.

    Fixture mode reads only the synthetic sites and approves the bundled workflow itself when the
    process starts. Personal mode builds research only when the owner enabled it
    (`PA_RESEARCH_ENABLED`): reading a travel site is a standing choice of theirs, made in
    `john onboard travel` or the settings file, and no workflow is approved for them (they run
    `john workflow seed flights`). Discovery of new workflows stays off in both."""
    if seams.research is not None:
        return seams.research
    fixture = settings.mode is RuntimeMode.FIXTURE
    if not fixture and not settings.research_enabled:
        return None
    from pa.browser.driver import FixtureBrowser
    from pa.workflows.research import ResearchSetup, fixture_sites

    folder = settings.fixture_dir if fixture else settings.data_dir
    profile = folder / "browser-profile"
    return ResearchSetup(
        sites=fixture_sites(),
        browser=lambda: FixtureBrowser(profile, clock),
        home_airport=settings.home_airport,
        seed_bundled=fixture,
        consent=lambda: fixture or settings.research_enabled,
    )


def _runtime_parts(
    settings: Settings, owner: OwnerId, seams: RuntimeSeams | None = None
) -> tuple[RuntimeParts, Callable[[], Awaitable[None]]]:
    """The real wiring of `pa run` (D3.14): the guarded local model; Gmail, Calendar and WhatsApp
    source factories (not ready until consent, a selection and a bridge exist); the production
    triage linker (`FactPublishingLinker` with the owner's handle on each connection); and the
    paired Telegram channel when the keyring has one. Also returns what to close at the end."""
    _load_runtime()
    seams = seams if seams is not None else RuntimeSeams()
    clock = seams.clock if seams.clock is not None else SystemClock()
    secrets = seams.secrets if seams.secrets is not None else open_windows_secret_store()
    env = (
        seams.telegram
        if seams.telegram is not None
        else TelegramEnvironment(
            data_dir=settings.data_dir, mode=settings.mode, secrets=secrets, clock=clock
        )
    )
    # Fixture mode skips the storage gate, so it never reads a real provider: the real Google
    # clients and the WhatsApp slot exist only in personal mode. A test hands in fakes through
    # the seams, which is the one way to have a source in fixture mode.
    personal = settings.mode is RuntimeMode.PERSONAL
    google: GoogleApis | None = seams.google
    if google is None and personal:
        google = HttpGoogleApis(secrets, clock=clock)
    bridge = seams.whatsapp_bridge
    live_whatsapp: WhatsAppBridgeSupplier | None = None
    if bridge is None and personal:
        # The real bridge of the paired account (None, so "not ready", until `john whatsapp pair`
        # wrote a session). It reads every chat but the ones the owner excluded (D3.21).
        live_whatsapp = WhatsAppBridgeSupplier(
            settings.data_dir, secrets, clock, settings.chat_body_days
        )
        bridge = live_whatsapp
    keep_text = (seams.retention if seams.retention is not None else personal) is True
    models: list[Model] = []
    extra = frozenset(h.strip() for h in settings.run_owner_handles.split(",") if h.strip())
    holder = StoreHolder()
    registry = SourceRegistry(settings)
    register_real_sources(
        registry,
        owner=owner,
        secrets=secrets,
        google=google,
        holder=holder,
        whatsapp_folder=whatsapp_dir(settings.data_dir),
        whatsapp_bridge=bridge,
        gmail_folder=gmail_dir(settings.data_dir),
        clock=clock,
    )

    def agent_model() -> Model:
        """The one local model, shared by triage and preparation (one GPU job at a time)."""
        if not models:
            models.append(
                seams.model() if seams.model is not None else _build_model(settings, clock)
            )
        return models[0]

    def triage(store: Store) -> TriageDeps:
        model = agent_model()
        linker = ProductionLinker(store, clock, owner, settings.mode)
        return TriageDeps(
            model,
            linker,
            owner_handles(store, owner) | extra,
            linker.issue,
            chat_gate=_chat_gate(ChatExclusions(whatsapp_dir(settings.data_dir))),
        )

    embedders: list[Embedder] = []
    chunks: list[ChunkIndex] = []

    def index(store: Store) -> ChunkIndex | None:
        """The hybrid profile's chunk index with its dense lane; the lexical profile (the
        default) builds nothing. `embed_on_index=False`: the supervisor's index pass decides when
        to embed, so its health lines can say whether vectors are missing. One index is built
        and shared with the ask step's retriever."""
        if settings.retrieval_profile is not RetrievalProfile.HYBRID:
            # Dropping processed message text needs the text chunked first: a chunk-only index
            # (no dense lane, no embedding) runs for that, and stays unused by search.
            if not keep_text:
                return None
            if not chunks:
                chunks.append(ChunkIndex(store, None, embed_on_index=False))
            return chunks[0]
        if chunks:
            return chunks[0]
        embedder = (
            seams.embedder()
            if seams.embedder is not None
            else OllamaEmbedder(
                settings.ollama_url,
                settings.embedding_model,
                query_timeout_s=settings.embed_query_timeout_s,
                cold_timeout_s=settings.embed_cold_timeout_s,
            )
        )
        embedders.append(embedder)
        dense = DenseIndex(store, embedder, clock=clock, min_cosine=settings.dense_min_cosine)
        chunks.append(ChunkIndex(store, dense, embed_on_index=False))
        return chunks[0]

    # The owner's trusted web sites (D5.7). One service for the process: its pending confirmation
    # codes live in it, so the Telegram loop, the plain-language `add_site` action and the
    # refresh task's registry all get this instance.
    shared_sites: list[SitesService] = []
    shared_web: list[WebServices] = []
    fetchers: list[HttpxFetcher] = []

    # The skill learner offers an Undo and the Telegram tap handler redeems it: both hold this one
    # book (AD-33).
    skill_undos = SkillUndos(clock)

    def sites(store: Store) -> SitesService:
        if not shared_sites:
            shared_sites.append(build_sites_service(store, clock, settings))
        return shared_sites[0]

    # The watched sites (AD-42), once for the process: its lock keeps one browser job at a time
    # across the watch task, the app's reads and sign-ins, and the chat's `site_read`. Fixture
    # mode reads only the synthetic Canvas-like page (`leho.fixture.invalid`).
    shared_browser_sites: list[BrowserSites] = []

    def browser_sites(store: Store) -> BrowserSites:
        if not shared_browser_sites:
            shared_browser_sites.append(
                BrowserSites(
                    store,
                    clock,
                    settings.data_dir,
                    browsers=None if personal else fixture_browsers(settings.data_dir, clock),
                    executable_path=_find_edge(),
                )
            )
        return shared_browser_sites[0]

    # The Tools service, once for the process (AD-38 H1b, D12): its pending disconnect requests
    # live in it, so they outlive a Telegram channel reopen and every interface sees the same
    # list. The standalone `john telegram run` and the terminal keep building their own.
    shared_tools: list[ToolsService] = []

    def tools(store: Store) -> ToolsService:
        if not shared_tools:
            shared_tools.append(
                tools_service(
                    store,
                    env,
                    lambda: web_search_state(settings.web_search, secrets).value,
                    lambda: registry,
                )
            )
        return shared_tools[0]

    # The confirmation desk, once for the process (AD-38 H1b): it lists and decides every held
    # change for the app over the books above, and its count is the `held` seam of every forget.
    shared_desk: list[ConfirmationDesk] = []
    shared_workflows: list[WiredWorkflows] = []

    def workflows(store: Store) -> WiredWorkflows | None:
        """Learned action workflows (AD-35), once for the process, personal mode only like the
        skill learner: a fixture or evaluation run learns nothing. The Telegram loop and the
        local channel get `.commands` (`/workflows`); the chat agent gets `.services`."""
        if personal and not shared_workflows:
            shared_workflows.append(
                wire_action_workflows(
                    store,
                    clock,
                    undos=skill_undos,
                    model=agent_model(),
                    ctx=issue_trusted_context(owner, TrustedChannel.OWNER_CHAT, settings.mode),
                )
            )
        return shared_workflows[0] if shared_workflows else None

    def confirmations(store: Store) -> ConfirmationDesk:
        if not shared_desk:
            shared_desk.append(
                ConfirmationDesk(
                    store,
                    clock,
                    owner,
                    skill_undos=skill_undos,
                    sites=sites(store),
                    tools=tools(store),
                )
            )
        return shared_desk[0]

    def web(store: Store) -> WebServices | None:
        if shared_web:
            return shared_web[0]
        fetcher = seams.web_fetcher
        if fetcher is None:
            if not personal:
                return None  # fixture mode never reads the live web
            made = HttpxFetcher.create()
            fetchers.append(made)
            fetcher = made
        shared_web.append(build_web_services(store, clock, settings, fetcher, sites=sites(store)))
        return shared_web[0]

    # One calendar adapter for both calendar capabilities (D4.15), personal mode only: fixture mode
    # never writes a real calendar. It reads the consent and the connection when it is used, so a
    # grant made after start-up takes effect on the next request, and it fails closed without one.
    calendar: CalendarPort | None = seams.calendar
    live_calendar: LiveCalendarAdapter | None = None
    if calendar is None and personal:
        live_calendar = LiveCalendarAdapter(
            secrets, lambda: holder.store, owner, settings.mode, clock=clock
        )
        calendar = live_calendar
    effect_adapters = calendar_writers(calendar)

    def ask(store: Store) -> AskDeps | None:
        """The owner's free-text questions (D4.11): the guarded model shared with triage, the
        conversation memory of the local owner connection (and the paired Telegram chat, when
        there is one), and the configured retrieval (lexical, or hybrid when the profile is on
        and its index exists). No Telegram pairing is needed (H1a-2): an owner without Telegram
        asks from the app and the terminal."""
        binding = load_binding(secrets)
        model = agent_model()
        lexical = EvidenceRetriever(store)
        shared = index(store)
        hybrid: HybridEvidenceRetriever | None = None
        if shared is not None and shared.dense is not None:
            hybrid = HybridEvidenceRetriever(store, shared, lexical)
        ctx = issue_trusted_context(owner, TrustedChannel.OWNER_CHAT, settings.mode)
        log, profile = conversation_services(
            store,
            ctx,
            clock,
            LOCAL_OWNER_CONNECTION_ID,
            held=confirmations(store).count,
            # The profile reads the facts of both control connections; an old, re-paired bot is
            # not among them. A pairing made after this start counts from the next one.
            also_connection_ids=(
                () if binding is None else (telegram_connection_id(binding.bot_id),)
            ),
        )
        retrieval: AskRetrieval | None = None
        if shared is not None and hybrid is not None:
            # Typed memory and messages with their neighbours, from the same hybrid index (the
            # lexical profile keeps the exact reads it always had).
            retrieval = AskRetrieval(
                store,
                clock,
                memory=MemoryIndex(store, shared, clock, owner_entity=profile.owner_entity),
                messages=hybrid,
            )
        # The owner's trusted web sites (D5.7), searched only when one is registered, in a corpus
        # and a prompt block of their own. With the hybrid profile the shared index (with its
        # dense lane) answers; with the lexical profile a plain index over the same store does.
        reference = ReferenceReader(
            store, shared if shared is not None and shared.dense is not None else ChunkIndex(store)
        )
        # The chat agent (AD-30): the context pack's readers and the tools' services over the
        # same store, retrieval and calendar adapter. Every owner turn takes this path.
        notes = OwnerNotes(store, clock)
        skills = SkillRegistry(store, clock)
        sources = SourceStatusReader(store)
        # On-request web search (D5.8): off until `john onboard web` stored a Tavily key. The
        # keyring is read at each use, so a key added while `john run` is up counts at once.
        web = build_web_search(
            enabled=settings.web_search,
            secrets=secrets,
            clock=clock,
            per_hour=settings.web_search_per_hour,
            per_day=settings.web_search_per_day,
        )
        # Programs the owner added (`john mcp add`, D11.7f): their tools reach the chat agent
        # only after `skill view <server>`; nothing starts until a real call.
        mcp = McpService(store, clock, data_dir=settings.data_dir, secrets=secrets)
        wired = workflows(store)
        chat_agent = ChatParts(
            context=ChatContextReader(
                store,
                clock,
                sources=sources,
                notes=notes,
                log=log,
                retrieval=retrieval,
                retriever=lexical,
                john_md=john_md_reader(settings.data_dir / "john.md"),
                skills=skills,
                shipped_skills=lambda: skills_view(shipped_skills(), web),
                program_skills=lambda ctx: skill_lines(mcp.registry, ctx),
                capability_gaps=lambda: capability_gaps(web),
                action_workflows=None if wired is None else wired.services,
            ),
            notes=notes,
            skills=skills,
            sources=sources,
            retrieval=retrieval,
            retriever=lexical,
            reference=reference,
            calendar=calendar,
            calendar_problem=None if live_calendar is None else live_calendar.problem,
            web=web,
            mcp=mcp,
        )
        if wired is not None:
            wired.index.bind_parts(
                chat_agent,
                clock=clock,
                store=store,
                owner=owner,
                control_connection_id=LOCAL_OWNER_CONNECTION_ID,
                owner_entity=profile.owner_entity,
                sites=sites(store),
            )
        return AskDeps(
            model=model,
            log=log,
            profile=profile,
            chat_agent=chat_agent,
            minimal_replies=minimal_replies_setting(env),
            # What the owner says about themselves is kept without the chat model's tool call
            # (D4.17f). Personal mode only: a fixture or evaluation run writes no notes.
            owner_facts=personal,
            # Skills John AI learns from what the owner asks repeatedly (AD-33, D4.17j). Personal
            # mode only, like the facts pass: a fixture or evaluation run learns nothing.
            skill_undos=skill_undos if personal else None,
            # A tainted chat turn's task or note change waits for a tap in every mode (D4.20):
            # the same book the Telegram tap handler redeems from.
            chat_edits=skill_undos.edits,
            action_workflows=None if wired is None else wired.services,
            awf_channel=None if wired is None else wired.channel,
            awf_commands=None if wired is None else wired.commands,
        )

    async def close() -> None:
        for model in models:
            await _close_model(model)
        for embedder in embedders:
            if isinstance(embedder, OllamaEmbedder):
                embedder.close()
        if isinstance(google, HttpGoogleApis):
            await google.aclose()
        for fetcher in fetchers:
            await fetcher.aclose()
        if live_whatsapp is not None:
            await live_whatsapp.aclose()

    exclusions = ChatExclusions(whatsapp_dir(settings.data_dir))

    def excluded_chats() -> dict[str, frozenset[str]]:
        # An unreadable exclusion file drops nothing (the gate treats it as "unknown" too).
        state = exclusions.read()
        return {WHATSAPP_PROVIDER: state.chats} if state.readable else {}

    def retention(store: Store) -> RetentionDeps | None:
        del store
        if not keep_text:
            return None
        return RetentionDeps(
            rules={
                WHATSAPP_PROVIDER: BodyRule(
                    settings.chat_body_days,
                    digest_version=digest_prompt_version(),
                    drop_chunks=True,
                ),
                # Mail is digested like a chat (MEM-MAIL), so its text waits for the digest too.
                # Its raw chunks stay: a mail thread stays searchable after its text goes.
                GMAIL_PROVIDER: BodyRule(
                    settings.mail_body_days, digest_version=digest_prompt_version()
                ),
            },
            digest_providers=frozenset({WHATSAPP_PROVIDER, GMAIL_PROVIDER}),
            scrub_log=None if live_whatsapp is None else live_whatsapp.live.scrub_through,
            excluded=excluded_chats,
        )

    def prepare(store: Store) -> PrepareDeps:
        # In personal mode a finished preparation may propose the calendar move its schedule
        # repair computed (`PA_PROPOSE_CALENDAR_MOVES`, on by default; AD-30 12.2). The move
        # waits for the owner. Fixture mode never writes a calendar, so it proposes none.
        # Flight research is the ladder over the registered sites; the supervisor binds it to
        # its store, index and cache (D5.6f).
        from pa.memory.notes import OwnerNotes
        from pa.ops.notes_profile import owner_notes_source

        planners = (
            (lazy_calendar_move_planner(store),)
            if personal and settings.propose_calendar_moves
            else ()
        )
        return PrepareDeps(
            agent_model(),
            planners=planners,
            research=_research_setup(settings, clock, seams),
            profile_source=owner_notes_source(OwnerNotes(store, clock)),
        )

    parts = RuntimeParts(
        registry=registry,
        secrets=secrets,
        guard=seams.guard,
        triage=triage,
        prepare=prepare,
        owner_channel=lambda store: open_telegram_channel(
            store,
            env,
            owner,
            ask_per_hour=settings.ask_rate_per_hour,
            sites=sites(store),
            effects=effect_adapters,
            web_search=lambda: web_search_state(settings.web_search, secrets).value,
            registry=lambda: registry,
            skill_undos=skill_undos,
            tools=tools(store),
            held=confirmations(store).count,
            workflows=None if (w := workflows(store)) is None else w.commands,
        ),
        # Presence only: tells "no bot token" from "no pairing" in the line `john run` prints.
        telegram_configured=lambda: env.secret_store().get(TOKEN_KEY) is not None,
        ask=ask,
        effect_adapters=effect_adapters,
        calendar_health=None if live_calendar is None else live_calendar.health,
        clock=clock,
        on_store=holder.set,
        announce_new_tasks=True,
        quiet_hours=settings.quiet_hours,
        briefing=lambda store: (
            BriefingDeps(
                model=agent_model(), daily=settings.briefing, weekly=settings.weekly_review
            )
            if settings.briefing or settings.weekly_review
            else None
        ),
        # Honing and the curator (D5.6c): personal mode only (the supervisor checks it again),
        # sharing the one local model; candidates are stored and announced, never activated.
        honing=(
            (lambda store: HoningDeps(model=agent_model()))
            if settings.mode is RuntimeMode.PERSONAL
            else None
        ),
        index=index,
        sites=sites,
        browser_sites=browser_sites,
        confirmations=confirmations,
        web=web,
        retention=retention,
    )
    return parts, close


def _run_runtime(args: argparse.Namespace, settings: Settings) -> int:
    _load_runtime()
    owner = args.owner or settings.run_owner
    if not owner:
        print(f"{owner_command('run')}: set PA_RUN_OWNER or pass --owner")
        return 1
    # The app's restart (AD-40) stops the supervisor gracefully, then this loop starts a new one
    # from the settings saved meanwhile (a model provider switch), keeping the app signed in.
    sessions: Sessions | None = None
    while True:
        try:
            parts, close = _runtime_parts(settings, OwnerId(owner))
        except PaError as exc:  # no Credential Manager on this platform
            print(f"{exc.category.value}: {exc.failure.message}")
            return 1
        try:
            restart, sessions = anyio.run(
                _serve_runtime, args, settings, OwnerId(owner), parts, close, sessions
            )
        except InstanceBusy:  # a second `john run`: one plain sentence, not a typed failure
            print(
                "John AI is already running (another `john run` holds it). "
                "Stop that one first: press Ctrl-C in its window."
            )
            return 1
        except PaError as exc:
            print(f"{exc.category.value}: {exc.failure.message}")
            return 1
        except KeyboardInterrupt:
            break  # Ctrl-C cancelled the main task after the supervisor drained and released it
        if not restart:
            break
        print(f"{owner_command('run')} restarting with the saved settings")
        try:
            settings = Settings(_env_file=env_search_paths())  # pyright: ignore[reportCallIssue]
        except ValidationError:  # an edited settings file: one typed line, never a traceback
            print(f"{owner_command('run')}: invalid_input: the saved settings no longer load")
            return 1
    print(f"{owner_command('run')} stopped")
    return 0


async def _serve_runtime(
    args: argparse.Namespace,
    settings: Settings,
    owner: OwnerId,
    parts: RuntimeParts,
    close: Callable[[], Awaitable[None]],
    sessions: Sessions | None,
) -> tuple[bool, Sessions | None]:
    """One supervisor until it stops; whether it asked to start again, and the app's sessions."""
    # `announce` prints the one line that says why Telegram is off, right after "started".
    supervisor = Supervisor(
        settings,
        parts,
        owner=owner,
        db_path=args.db,
        announce=print,
        app_sessions=sessions,
    )
    restore = install_stop_signals(supervisor)
    logging_handle = configure_logging(settings.data_dir)  # `john logs` reads this file
    try:
        # Said before "started", so a second `john run` never claims to have started. The
        # supervisor takes the lock itself, so a race still ends in the same sentence.
        if lock_is_held(args.db if args.db is not None else database_path(settings)):
            raise InstanceBusy(ErrorCategory.SOURCE_UNAVAILABLE, "the instance lock is held")
        print(f"{owner_command('run')} started; Ctrl-C or SIGTERM stops it")
        await supervisor.run()
    finally:
        restore()
        await close()
        logging_handle.stop()
    return supervisor.restart_requested, supervisor.app_sessions


def _run_sync_now(args: argparse.Namespace, settings: Settings) -> int:
    _load_runtime()
    owner = args.owner or settings.run_owner
    if not owner:
        print(f"{owner_command('sync')}: set PA_RUN_OWNER or pass --owner")
        return 1
    # Checked before the secret store and adapters are built, so a running `pa run` gets this
    # answer on every platform; `sync_now` checks again under the lock.
    if lock_is_held(args.db if args.db is not None else database_path(settings)):
        print(RUN_ACTIVE_MESSAGE)
        return 1
    try:
        parts, close = _runtime_parts(settings, OwnerId(owner))
    except PaError as exc:
        print(f"{exc.category.value}: {exc.failure.message}")
        return 1

    async def once() -> int:
        try:
            return await sync_now(
                settings,
                parts,
                OwnerId(owner),
                ConnectionId(args.connection),
                print,
                db_path=args.db,
            )
        finally:
            await close()

    return anyio.run(once)


# --- `john app` (AD-36) -------------------------------------------------------------------------


def _find_edge() -> Path | None:
    """Edge from its standard install folders. Never from the PATH or the working directory, so a
    planted `msedge.exe` is never run."""
    for variable in ("ProgramFiles(x86)", "ProgramFiles"):
        base = os.environ.get(variable)
        if base:
            candidate = Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if candidate.is_file():
                return candidate
    return None


def open_app_window(url: str) -> bool:
    """An Edge app window on Windows (no tabs, no address bar). True when one was started; False
    when Edge is not in its standard folder, and the caller prints the link instead. There is no
    fallback to the default browser: `BROWSER` or the registry would choose the program. The URL
    is one argument of an argument list, never a shell line. The window uses the owner's default
    Edge profile, which is acceptable: the session is a token kept for this origin alone."""
    if sys.platform != "win32":
        return False
    edge = _find_edge()
    if edge is None:
        return False
    try:
        subprocess.Popen(  # noqa: S603 - a fixed program path and one argument, no shell
            [str(edge), f"--app={url}"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
    except OSError:
        return False
    return True


def run_app_command(
    args: argparse.Namespace,
    settings: Settings,
    *,
    say: Callable[[str], None] = print,
    open_window: Callable[[str], bool] = open_app_window,
    held: Callable[[Path], bool] | None = None,
    alive: Callable[[int], bool] | None = None,
    clock: Clock | None = None,
) -> int:
    """`john app`: mint a one-time sign-in link for the running app and open it.

    With `--json` it prints one JSON line and never opens a window. Exit 1 when `john run` is not
    running or the app is off; 0 when the link was opened or, with
    no window to open, printed. It opens no database and calls no model. The code appears only in
    the link it opens or prints, and a failure prints a fixed sentence, never the code."""
    from pa.appserver.auth import LOGIN_TTL, LoginCodes
    from pa.appserver.files import HOST, find_running_app, login_file
    from pa.ops.file_lock import LockBusy

    as_json = bool(getattr(args, "json", False))

    def fail(error: str, sentence: str) -> int:
        say(json.dumps({"schema": 1, "error": error}, sort_keys=True) if as_json else sentence)
        return 1

    if not settings.app_enabled:
        return fail(
            "app_off",
            "The John AI app is off. Set PA_APP_ENABLED=true and restart john run to turn it on.",
        )
    db = getattr(args, "db", None) or database_path(settings)
    running = (
        find_running_app(settings, db, held=held or lock_is_held, alive=alive or pid_alive)
        is not None
    )
    if not running:
        return fail(
            "not_running",
            "John AI is not running, so there is no app to open. "
            f"Start it with {owner_command('run')}.",
        )
    try:
        code = LoginCodes(login_file(settings.data_dir), clock or SystemClock()).mint()
    except (OSError, LockBusy):
        return fail(
            "write_failed",
            "John AI could not write the sign-in link. Check that its data folder can be written.",
        )
    url = f"http://{HOST}:{settings.app_port}/#login={code}"
    if as_json:
        seconds = int(LOGIN_TTL.total_seconds())
        say(json.dumps({"schema": 1, "url": url, "expires_in_seconds": seconds}, sort_keys=True))
        return 0
    minutes = int(LOGIN_TTL.total_seconds() // 60)
    if not args.no_open and open_window(url):
        say(f"Opening the John AI app. The link works once, for {minutes} minutes.")
        return 0
    say(f"Open this link in your browser; it works once, for {minutes} minutes:\n{url}")
    return 0


def _run_is_active(args: argparse.Namespace) -> bool:
    """Does a `pa run` hold the instance lock of the database this consent is for (`--db`, else
    the default one)?"""
    db = getattr(args, "db", None)
    # `_env_file` is a runtime-only pydantic-settings argument, absent from the typed signature.
    settings = Settings(_env_file=env_search_paths())  # pyright: ignore[reportCallIssue]
    return lock_is_held(db if db is not None else database_path(settings))


def cli_ask_deps(
    settings: Settings,
    owner: OwnerId,
    store: Store,
    secrets: SecretStore | None = None,
    seams: RuntimeSeams | None = None,
) -> tuple[AskDeps | None, Callable[[], Awaitable[None]]]:
    """The ask path for the `john` session: what `pa run` answers a Telegram question with, built
    from the same wiring (the guarded local model, the configured retrieval, the paired control
    chat's conversation memory), over the keyring the session already opened."""
    _load_runtime()
    if seams is None:
        seams = RuntimeSeams(secrets=secrets)
    parts, close = _runtime_parts(settings, owner, seams)
    ask = parts.ask
    return (None if ask is None else ask(store)), close


def main(
    argv: Sequence[str] | None = None,
    *,
    prog: str | None = None,
    seams: ProgramSeams | None = None,
) -> int:
    seams = seams or ProgramSeams()
    try:
        return _main(argv, prog=prog, seams=seams)
    except ValidationError as exc:
        if exc.title != "Settings":
            raise
        # A bad `.env` value: one typed line that never shows the value, never a traceback.
        print(invalid_settings_line(exc, seams))
        return 1


def _main(argv: Sequence[str] | None, *, prog: str | None, seams: ProgramSeams) -> int:
    os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")
    prog = prog or detect_prog(sys.argv[0] if argv is None else None)
    if seams.ask_deps is None:
        seams.ask_deps = cli_ask_deps
    words = list(sys.argv[1:] if argv is None else argv)
    if words[:1] == ["eval"]:
        # Everything after `eval` is the harness's own command line, `--help` included (argparse's
        # REMAINDER does not take a leading option). It runs in its own process: the runtime
        # never imports the evaluation package.
        from pa.cli.developer import run_evaluation

        return run_evaluation(words[1:], prog)
    # Registers the note eraser the deletion manifest's reapply needs (restore, start): without
    # it a listed note would fail closed. Explicit here, not left to a lazy import elsewhere.
    import pa.memory.notes  # noqa: F401  # imported for its registration

    args = build_parser(prog).parse_args(words)
    if args.command in SCREEN_OWNER_VERBS and args.db is None and args.owner is None:
        # The designed screens. With an explicit database or owner the old plain text stays.
        return run_program_command(args, load_settings(seams), prog=prog, seams=seams) or 0
    if args.command == "recovery":
        return run_recovery(args)
    if args.command == "workflow":
        if args.db is None or args.owner is None:
            workflow_settings = load_settings(seams)
            if args.db is None:
                args.db = database_path(workflow_settings)
            if args.owner is None:
                args.owner = workflow_settings.run_owner
        return run_workflow_command(args, print)
    if args.command in CLI_VERBS:
        return run_owner_cli(args, print)
    if args.command == "fixture":
        if args.fixture_command == "d5":
            from pa.ops.d5_fixture import run_d5_demo

            try:
                report = asyncio.run(run_d5_demo(args.db))
            except PaError as exc:
                print(exc)
                return 1
            print("D5_DEMO " + json.dumps(report, sort_keys=True))
            return 0
        if args.fixture_command in {"g1", "g2"}:
            from pa.ops.g_fixture import run_g1_demo, run_g2_demo

            demo = run_g1_demo if args.fixture_command == "g1" else run_g2_demo
            try:
                report = asyncio.run(demo(args.db))
            except PaError as exc:
                print(exc)
                return 1
            print(f"{args.fixture_command.upper()}_DEMO " + json.dumps(report, sort_keys=True))
            return 0
        if args.fixture_command == "d4":
            from pa.ops.d4_fixture import run_d4_demo

            try:
                report = asyncio.run(run_d4_demo(args.db))
            except PaError as exc:
                print(exc)
                return 1
            print("D4_DEMO " + json.dumps(report, sort_keys=True))
            return 0
        if args.cancel and not args.triage:
            build_parser().error("--cancel requires --triage")
        try:
            if args.triage:
                # BaseSettings 2.16 accepts _env_file; Pyright's synthesized field signature
                # omits it. Fixture commands must not open a developer's .env file.
                settings = Settings(
                    _env_file=None,  # pyright: ignore[reportCallIssue] - runtime-only argument
                    mode=RuntimeMode.FIXTURE,
                    model_provider=ModelProvider.OLLAMA,
                )
                host = check_ollama_host(settings)
                if host.status is Status.FAIL:
                    print(host.detail)
                    return 1
                succeeded = asyncio.run(
                    _run_owned_fixture_triage(
                        _fixture_db_path(args.db),
                        settings,
                        fixture_path=FIXTURE_CANCEL if args.cancel else FIXTURE_CHAT,
                    )
                )
                return 0 if succeeded else 1
            run_fixture(_fixture_db_path(args.db))
        except PaError as exc:
            print(exc)
            return 1
        return 0
    if args.command == "google":
        from pa.connectors.google_auth import run_google_command, terminal_confirm

        if args.google_command == "consent" and _run_is_active(args):
            # Consent replaces the credential `pa run` is syncing with; stop it first, as
            # `pa connect` requires.
            print(f"{RUN_BUSY_MESSAGE}, then consent")
            return 1
        return run_google_command(args, print, confirm=terminal_confirm())
    if args.command == "onboard":
        # Reads its own settings (the `.env` it may be about to create), so it comes first.
        return run_onboard_command(args, prog=prog, seams=seams)
    settings = load_settings(seams)
    if args.command == "app":
        return run_app_command(args, settings)
    if args.command is None and prog == "john":
        return run_bare_session(args, settings, prog=prog, seams=seams)
    gate = first_run_for(args, settings, prog=prog, seams=seams)
    if gate is not None:
        return gate
    if args.command is None:
        build_parser(prog).print_help()
        return 0
    handled = run_program_command(args, settings, prog=prog, seams=seams)
    if handled is not None:
        return handled
    if args.command == "sources":
        return run_sources_command(
            args,
            settings,
            print,
            read=seams.read or input,
            interactive=None if seams.stdin_tty is None else seams.stdin_tty(),
            clock=seams.clock,
        )
    if args.command in ("setup", "connect"):
        return run_onboarding_command(args, settings, print)
    if args.command == "run":
        return _run_runtime(args, settings)
    if args.command == "sync":
        return _run_sync_now(args, settings)
    if args.command == "telegram":
        return run_telegram_command(
            args,
            print,
            TelegramEnvironment(
                data_dir=settings.data_dir,
                mode=settings.mode,
                default_owner=settings.run_owner,
                earlier_next=lambda: earlier_next_action(settings),
            ),
        )
    if args.command == "backup":
        from pa.ops.backup import run_backup_command

        return run_backup_command(args, settings, print)
    if args.command == "whatsapp":
        from pa.connectors.neonize_bridge import run_whatsapp_pair_command

        return run_whatsapp_pair_command(
            settings.data_dir,
            print,
            timeout_s=args.timeout_seconds,
            linger_s=args.linger_seconds,
            settings=settings,
        )
    if args.command == "probe" and args.name == WHATSAPP_PROBE:
        from pa.ops.live_probes import run_whatsapp_probe_command

        return run_whatsapp_probe_command(args.minutes, args.out, settings.data_dir, print)
    if args.command == "probe" and args.name == CLAUDE_PROBE:
        from pa.ops.hosted_check import run_claude_probe_command

        return run_claude_probe_command(settings, input, print)
    if args.command == "probe" and args.name in LIVE_PROBES:
        from pa.ops.live_probes import run_live_probe_command

        return run_live_probe_command(args.name, args.out, settings.data_dir / "probes", print)
    if args.command == "probe":
        host = check_ollama_host(settings)
        if host.status is Status.FAIL:
            print(host.detail)
            return 1
        # These probes measure the local Ollama whatever `PA_MODEL_PROVIDER` says (AD-34 section
        # 5), so they are handed settings pinned to it. Done per call here, not at the dispatcher
        # for every `probe` name: a later `claude` probe must be able to run on the hosted model.
        report = _probe(settings.model_copy(update={"model_provider": ModelProvider.OLLAMA}), args)
        if args.name == "tokens" and getattr(args, "apply_calibration", False):
            from pa.agents.tokens import Calibration, calibration_file

            kept = Calibration()
            kept.bind(calibration_file(settings.data_dir))
            summary = report.get("summary")
            suggested = summary.get("suggested_factors", {}) if isinstance(summary, dict) else {}
            print(f"calibration adopted: {kept.adopt(suggested)}")
        if args.out is not None:
            print(f"wrote {write_report(report, args.out)}")
        else:
            print(json.dumps(report, indent=2, sort_keys=True))
        return 1 if "error" in report else 0
    return 2

"""Runtime settings, read from `PA_*` environment variables or a local `.env` file.

Settings hold locations and model choices only. Tokens and passwords never go here
or in `.env`: they belong in the operating-system keyring.
"""

from __future__ import annotations

import os
import sys
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import (
    Field,
    NonNegativeInt,
    PositiveFloat,
    PositiveInt,
    PrivateAttr,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from pa.core.models import RuntimeMode

if TYPE_CHECKING:
    from pa.channel.quiet_hours import QuietHours

APP_DIR_NAME = "personal-assistant-agent"


class RetrievalProfile(StrEnum):
    """How the context builder selects history evidence (`PA_RETRIEVAL_PROFILE`).

    `lexical` is the default and the reference: the whole-message lexical projection, unchanged.
    `hybrid` fuses the chunk index's lexical lane with the dense lane by RRF (D4.9)."""

    LEXICAL = "lexical"
    HYBRID = "hybrid"


class ModelProvider(StrEnum):
    """Where operational inference runs (`PA_MODEL_PROVIDER`, AD-34).

    `ollama` is the default and the measured reference: the local model on loopback.
    `anthropic` is the owner's opt-in: prompts, with the chat, mail and calendar text in them,
    go to the Claude API. The two never back each other up; a failed call is a typed failure."""

    OLLAMA = "ollama"
    ANTHROPIC = "anthropic"


# The hosted provider's one host and its keyring entry. Constants, not settings: a setting could
# send the stored key to another host, and a key in `.env` would sit in a plain file.
HOSTED_MODEL_HOST = "api.anthropic.com"
HOSTED_KEY_NAME = "anthropic_api_key"  # the keyring entry's name, not a credential

_MODEL_ID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-")
_MODEL_ID_MAX = 64


def default_data_dir() -> Path:
    """Per-user data directory, outside the repository.

    Windows: %LOCALAPPDATA%\\personal-assistant-agent. Elsewhere: the XDG data home.
    """
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
        root = Path(base) if base else Path.home() / "AppData" / "Local"
        return root / APP_DIR_NAME
    xdg = os.environ.get("XDG_DATA_HOME")
    root = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return root / APP_DIR_NAME


class Settings(BaseSettings):
    """Process-wide settings. Construct once at startup and pass it down."""

    model_config = SettingsConfigDict(
        env_prefix="PA_",
        env_file=".env",
        # utf-8-sig reads a file with or without a byte-order mark; PowerShell's `utf8` writes one,
        # and it would otherwise become part of the first key and silently drop that setting.
        env_file_encoding="utf-8-sig",
        extra="ignore",
    )

    mode: RuntimeMode = Field(
        default=RuntimeMode.FIXTURE,
        description="fixture (synthetic data, no credentials) or personal (refused until the "
        "storage gate passes). Anything else is rejected.",
    )
    data_dir: Path = Field(
        default_factory=default_data_dir,
        description="Database, browser profile, sessions and logs. Never inside the repository.",
    )
    ollama_url: str = Field(
        default="http://127.0.0.1:11434",
        description="Ollama server root, without /v1.",
    )
    agent_model: str = Field(
        default="pa-qwen3.5-4b:8k",
        description="Ollama model built from models/Modelfile.",
    )
    agent_num_ctx: int = Field(
        default=8192,
        ge=2048,
        description="Context size the agent model must run with (architecture rule H-1).",
    )

    # --- opt-in hosted model (AD-34). Local unless the owner sets the provider and stores a key.

    model_provider: ModelProvider = Field(
        default=ModelProvider.OLLAMA,
        description="`ollama` (default, the local model) or `anthropic` (the Claude API). The "
        "hosted provider sends every prompt, with the chat, mail and calendar text in it, to "
        "api.anthropic.com, and needs a key stored by `john onboard`. Neither provider is a "
        "fallback for the other. Anything else is rejected.",
    )
    claude_model: str = Field(
        default="claude-haiku-5-5",
        description="Claude model ID used when PA_MODEL_PROVIDER=anthropic.",
    )
    claude_calls_per_day: int = Field(
        default=2000,
        ge=1,
        le=100_000,
        description="Most hosted model calls in one day; further calls fail as rate_limited. "
        "Sized for claude-haiku-5-5. A guard in code, not a budget: the spend limit that holds "
        "is the one set in the Anthropic Console.",
    )
    claude_monthly_budget_usd_cents: int = Field(
        default=10_000,
        ge=1,
        le=10_000_000,
        description="Estimated hosted spend allowed in one calendar month (UTC), in US cents, "
        "the currency the provider bills in. A call that could pass it fails as "
        "budget_exhausted before it is sent. The estimate comes from reported token counts "
        "and a price table in code, so it can drift from the invoice.",
    )

    # --- `pa run` (D3.7). Intervals are whole seconds; every one must be positive. -----------

    run_owner: str | None = Field(
        default=None,
        description="Owner ID `john run` and `john sync --now` act for (or pass --owner).",
    )
    run_owner_handles: str = Field(
        default="",
        description="Comma-separated handles that count as the owner's own in source chats.",
    )
    run_gmail_interval_s: PositiveInt = Field(default=300, description="Gmail base interval.")
    run_calendar_interval_s: PositiveInt = Field(default=600, description="Calendar base interval.")
    run_whatsapp_interval_s: PositiveInt = Field(
        default=60, description="WhatsApp base interval when the bridge pushes nothing."
    )
    run_default_interval_s: PositiveInt = Field(
        default=300, description="Base interval of a provider with no entry of its own."
    )
    run_retry_delay_s: PositiveInt = Field(
        default=5,
        description="Wait before a sync run resumes a batch that is still staging, or retries "
        "after a lost race.",
    )
    run_start_jitter_s: NonNegativeInt = Field(
        default=10,
        description="A (re)started sync task waits a random 0 to this many seconds before its "
        "first run, so connections do not all call their providers together.",
    )
    run_sync_concurrency: PositiveInt = Field(
        default=2, description="Sync slices that may run at once across connections."
    )
    run_outbox_tick_s: PositiveInt = Field(
        default=30, description="Reminder delivery and reconcile pass."
    )
    run_triage_idle_s: PositiveInt = Field(
        default=5, description="Triage worker sleep when no job is due."
    )
    run_telegram_poll_timeout_s: PositiveInt = Field(
        default=5,
        description="Long-poll length under `john run`; short, so shutdown waits at most this "
        "long for a poll in flight.",
    )
    run_backup_interval_h: PositiveInt = Field(default=24, description="Scheduled backup period.")
    run_backup_keep: PositiveInt = Field(default=7, description="Scheduled backups kept.")
    run_prune_interval_h: PositiveInt = Field(
        default=24, description="Owner-command receipt prune period."
    )
    run_shutdown_grace_s: PositiveFloat = Field(
        default=10.0, description="How long in-flight work may finish after a stop request."
    )
    app_enabled: bool = Field(
        default=True,
        description="Serve the John AI app on 127.0.0.1 while `john run` runs (AD-36). Off: no "
        "port is opened.",
    )
    app_port: int = Field(
        default=8765,
        ge=1024,
        le=65535,
        description="Loopback port of the John AI app. Fixed, so the app's origin stays the same "
        "between runs; the app listens on 127.0.0.1 only.",
    )
    app_remote_port: int | None = Field(
        default=None,
        ge=1024,
        le=65535,
        description="Loopback port the tailnet's HTTPS is forwarded to when the app is used away "
        "from home (AD-41, Advanced). Default: the app port + 1. Nothing listens on it unless the "
        "owner turned remote access on.",
    )
    chat_body_days: NonNegativeInt = Field(
        default=7,
        le=3650,
        description="WhatsApp message text is read in full, processed, and its raw text dropped "
        "this many days after it was stored (never before triage and indexing finished). 0 drops "
        "it as soon as it is processed. What was derived from it stays (AD-31).",
    )
    mail_body_days: NonNegativeInt = Field(
        default=90,
        le=3650,
        description="The same for Gmail message text. The calendar's event text is never dropped.",
    )

    triage_undated_max_age_days: int = Field(
        default=14,
        ge=1,
        le=3650,
        description="A message older than this many days that names no date is read as history "
        "and makes no task. Mail about a date that has passed is skipped after 48 hours.",
    )
    new_task_notices_per_hour: PositiveInt = Field(
        default=10,
        description="At most this many new-task notices go to the control chat in any rolling "
        'hour. The rest are announced by one content-free "+N more new tasks, see /tasks" '
        "line (at most one per hour).",
    )

    quiet_start: str = Field(
        default="22:00",
        description="Quiet hours start, HH:MM on the Europe/Brussels wall clock (D6.9). Non-urgent "
        "owner notices are held from here until `PA_QUIET_END`; the same time for both turns "
        "quiet hours off.",
    )
    quiet_end: str = Field(default="08:00", description="Quiet hours end, HH:MM (D6.9).")
    briefing: bool = Field(
        default=True, description="Send one morning briefing when quiet hours end (D6.9)."
    )
    weekly_review: bool = Field(
        default=True, description="Send a short weekly review on Sunday evening (D6.9)."
    )
    voice: Literal["model", "off"] = Field(
        default="model",
        description="`model` (default): the notices and command replies code wrote are said in "
        "the model's own words, checked by structure, and a chat question the model could not "
        "take is asked again instead of getting a fixed line (D4.18). `off`: code text is sent.",
    )

    ask_rate_per_hour: PositiveInt = Field(
        default=20,
        description="At most this many free-text questions to John (the model is asked) are "
        "accepted from the owner in any rolling hour (D4.11). Over the cap the owner gets one "
        "fixed line and the model is not called. Commands and greetings do not count.",
    )

    propose_calendar_moves: bool = Field(
        default=True,
        description="`john run` proposes the calendar move its schedule repair computed for a "
        "clashing meeting (personal mode; AD-30 12.2). The move still waits for the owner: one "
        "tap on Confirm, or the typed /approve line. Set false to keep preparing tasks without "
        "ever proposing a change to the calendar.",
    )

    retrieval_profile: RetrievalProfile = Field(
        default=RetrievalProfile.LEXICAL,
        description="lexical (the default and the reference) or hybrid (lexical plus the dense "
        "lane, fused by RRF). Anything else is rejected. hybrid needs the embedding model "
        "(`nomic-embed-text`) on the local Ollama; without it a search is lexical and marked "
        "degraded.",
    )

    embedding_model: str = Field(
        default="nomic-embed-text",
        min_length=1,
        description="Ollama embedding model for the dense lane. A different model (or a "
        "re-pulled one) starts a new index generation and is rebuilt lazily.",
    )
    dense_min_cosine: float = Field(
        default=0.2,
        ge=-1.0,
        le=1.0,
        description="Dense lane floor: a chunk whose cosine to the query is lower is not a dense "
        "candidate. Uncalibrated for nomic-embed-text; the local test prints the numbers to "
        "choose it from.",
    )
    embed_query_timeout_s: PositiveFloat = Field(
        default=5.0,
        description="Timeout of the embedding calls a search waits on (the digest check, the "
        "dimension probe and the query vector). Document embedding at index time keeps its "
        "own, longer timeout. After a failure the dense lane is skipped for 60 seconds.",
    )

    embed_cold_timeout_s: PositiveFloat = Field(
        default=30.0,
        description="Timeout of a search's embedding call when the model may have been unloaded "
        "(the first call in the process, or none succeeded for the 5-minute keep_alive): loading "
        "it took 13.7 s in the embeddings probe, which the 5 s query timeout cut off. Never "
        "shorter than PA_EMBED_QUERY_TIMEOUT_S.",
    )

    observation_ttl_offers_min: int = Field(
        default=30,
        ge=1,
        le=10_080,
        description="Minutes an observed set of flight offers is served again to the identical "
        "typed request without a browser run (D5.6e). After it the request runs again.",
    )
    observation_ttl_prices_min: int = Field(
        default=30,
        ge=1,
        le=10_080,
        description="Minutes an observed price or availability is served again.",
    )
    observation_ttl_deadlines_h: int = Field(
        default=24,
        ge=1,
        le=168,
        description="Hours an observed deadline is served again.",
    )
    observation_ttl_hours_h: int = Field(
        default=24,
        ge=1,
        le=168,
        description="Hours observed opening hours are served again.",
    )

    # --- trusted web sites (D5.7, AD-26). The owner registers a site; these only bound it. -----

    web_max_sites: int = Field(
        default=20,
        ge=1,
        le=100,
        description="Most trusted web sites the owner can register (`/sites add`).",
    )
    web_refresh_hours: int = Field(
        default=24,
        ge=1,
        le=720,
        description="How often a trusted site is read again unless the owner chose otherwise.",
    )
    web_ttl_hours: int = Field(
        default=168,
        ge=1,
        le=2160,
        description="Hours a fetched page keeps answering after the last visit that saw it. A "
        "site that stays unreachable for longer stops answering.",
    )
    web_site_chunk_cap: int = Field(
        default=1500,
        ge=10,
        le=20_000,
        description="Most reference chunks kept per site; the oldest pages are dropped first.",
    )
    web_total_chunk_cap: int = Field(
        default=4000,
        ge=10,
        le=50_000,
        description="Most reference chunks kept across all sites; the oldest pages go first.",
    )
    web_refresh_tick_s: PositiveInt = Field(
        default=300,
        description="How often `john run` looks for a trusted site whose refresh is due.",
    )

    # --- on-request web search (D5.8, AD-30 6). Off until a key is in the keyring. ------------

    web_search: bool = Field(
        default=True,
        description="`PA_WEB_SEARCH=off` turns web search off even when a Tavily key is stored. "
        "With the default the feature is still off until `john onboard web` stored a key.",
    )
    web_search_per_hour: int = Field(
        default=5, ge=1, le=100, description="Most web searches John AI makes in one hour."
    )
    web_search_per_day: int = Field(
        default=20, ge=1, le=1000, description="Most web searches John AI makes in one day."
    )

    home_airport: str | None = Field(
        default=None,
        description="The owner's own departure airport (three letters, for example BRU): the "
        "fallback when no preference was stated (D5.6f). A value John AI cannot search from is "
        "not used and is explained by `john doctor` and `john status`, not a crash on start-up.",
    )
    research_enabled: bool = Field(
        default=False,
        description="The owner's standing consent for John AI to read flight prices on a travel "
        "site (D6.8). Off in personal mode until the owner turns it on (`john onboard travel` "
        "does, after asking); fixture mode reads only the synthetic sites in the repository. "
        "What is read is typed search fields only, from sites the application registered.",
    )

    _home_airport_problem: str | None = PrivateAttr(default=None)

    @model_validator(mode="after")
    def _unused_unsupported_home_airport(self) -> Settings:
        """Keep an airport the research cannot start from out of use and say why. Refusing it
        here would stop `john run`, `john status` and `john onboard` (the very command that
        fixes it) for a setting only flight search reads."""
        from pa.memory.places import supported_departure, supported_departure_codes

        value = self.home_airport
        if value == "":  # `PA_HOME_AIRPORT=` is "not set"
            object.__setattr__(self, "home_airport", None)
        elif value is not None and not supported_departure(value):
            self._home_airport_problem = (
                f"PA_HOME_AIRPORT is not an airport John AI can search from "
                f"({', '.join(supported_departure_codes())}); it is not used"
            )
            object.__setattr__(self, "home_airport", None)
        return self

    @property
    def home_airport_problem(self) -> str | None:
        """Why the configured home airport is not used, in owner words, or None."""
        return self._home_airport_problem

    @field_validator("quiet_start", "quiet_end")
    @classmethod
    def _clock_time(cls, value: str) -> str:
        from pa.channel.quiet_hours import parse_clock_time

        parse_clock_time(value)  # raises ValueError for anything but HH:MM
        return value.strip()

    @property
    def quiet_hours(self) -> QuietHours | None:
        """The configured window, or None when start and end are the same time (off)."""
        from pa.channel.quiet_hours import QuietHours, parse_clock_time

        start, end = parse_clock_time(self.quiet_start), parse_clock_time(self.quiet_end)
        return None if start == end else QuietHours(start, end)

    @field_validator("ollama_url")
    @classmethod
    def _normalise_ollama_url(cls, value: str) -> str:
        url = value.strip().rstrip("/")
        if not url.startswith(("http://", "https://")):
            raise ValueError("PA_OLLAMA_URL must start with http:// or https://")
        if url.endswith("/v1"):
            raise ValueError("PA_OLLAMA_URL is the server root; leave out /v1")
        return url

    @field_validator("claude_model")
    @classmethod
    def _check_claude_model(cls, value: str) -> str:
        """A model ID is lowercase letters, digits and hyphens. Checked here so a typo or a pasted
        URL stops the start instead of reaching the provider as part of a request."""
        if (
            not value.startswith("claude-")
            or len(value) > _MODEL_ID_MAX
            or not set(value) <= _MODEL_ID_CHARS
        ):
            raise ValueError("PA_CLAUDE_MODEL must be a Claude model ID such as claude-haiku-5-5")
        return value

    @property
    def fixture_dir(self) -> Path:
        """Where fixture mode keeps its own database, apart from any personal data."""
        return self.data_dir / "fixture"

    @property
    def ollama_openai_url(self) -> str:
        """OpenAI-compatible endpoint used by Pydantic AI's OllamaModel."""
        return f"{self.ollama_url}/v1"

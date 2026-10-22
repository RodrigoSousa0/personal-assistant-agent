"""Runtime settings, read from `PA_*` environment variables or a local `.env` file.

Settings hold locations and model choices only. Tokens and passwords never go here
or in `.env`: they belong in the operating-system keyring.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from pa.core.models import RuntimeMode

APP_DIR_NAME = "personal-assistant-agent"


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
        env_file_encoding="utf-8",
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

    @field_validator("ollama_url")
    @classmethod
    def _normalise_ollama_url(cls, value: str) -> str:
        url = value.strip().rstrip("/")
        if not url.startswith(("http://", "https://")):
            raise ValueError("PA_OLLAMA_URL must start with http:// or https://")
        if url.endswith("/v1"):
            raise ValueError("PA_OLLAMA_URL is the server root; leave out /v1")
        return url

    @property
    def fixture_dir(self) -> Path:
        """Where fixture mode keeps its own database, apart from any personal data."""
        return self.data_dir / "fixture"

    @property
    def ollama_openai_url(self) -> str:
        """OpenAI-compatible endpoint used by Pydantic AI's OllamaModel."""
        return f"{self.ollama_url}/v1"

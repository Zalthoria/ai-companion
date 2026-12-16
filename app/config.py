"""Runtime settings, read from environment variables or a .env file.

Everything that touches the model is configured here so the app stays
backend-agnostic: llama.cpp server, KoboldCpp and TabbyAPI all expose an
OpenAI-compatible API, so only the URL and model name change.
"""

import os
import sys
from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _default_data_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        return base / "AICompanion"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "ai-companion"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="AIC_", extra="ignore")

    # --- Server -----------------------------------------------------------
    host: str = "127.0.0.1"  # keep local; expose through `tailscale serve`
    port: int = 8710
    # Chats, memories and images live here: OUTSIDE the repo on purpose, so
    # they can never be committed or seen by anyone working on the code.
    data_dir: Path = Field(default_factory=lambda: _default_data_dir())
    allow_registration: bool = False  # the very first account can always register and becomes admin
    cookie_secure: bool = False  # set true when served over HTTPS (tailscale serve)

    # --- Text model (OpenAI-compatible) ----------------------------------
    llm_base_url: str = "http://127.0.0.1:8080/v1"
    llm_api_key: str = "none"
    llm_model: str = "local-model"
    llm_timeout_s: float = 300.0
    # Some backends reject response_format; turn off if structured calls fail.
    llm_supports_json_mode: bool = True

    # Sampling defaults for the main reply
    temperature: float = 0.9
    top_p: float = 0.95
    min_p: float = 0.05
    repetition_penalty: float = 1.05
    # Ollama applies these on top of the Modelfile's repeat_penalty. Stacked, they
    # starve common words and the model spirals into synonym lists, so default off.
    frequency_penalty: float = 0.0
    presence_penalty: float = 0.0
    # Stop a streamed reply that has gone off the rails (see engine.degenerate_at).
    degeneration_guard: bool = True
    # Prefix the user's turns with their name in the prompt (helps with pronouns).
    label_user_turns: bool = True
    # Ask the server for real token counts (stream_options.include_usage) to
    # check the prompt actually fit. Turn off if your backend rejects it.
    llm_stream_usage: bool = True

    # --- Context budget (tokens) -----------------------------------------
    # Must match (or be below) the context size the backend was started with.
    context_size: int = 16384
    max_reply_tokens: int = 600
    budget_summaries: int = 1500  # "story so far"
    budget_memories: int = 800  # retrieved long-term facts
    min_recent_messages: int = 6  # always keep at least this many recent messages verbatim
    # Unsummarised history above this many tokens triggers a rolling summary.
    summarize_trigger_tokens: int = 6000
    summarize_chunk_messages: int = 16
    # Rough chars-per-token used when the backend can't count tokens for us.
    chars_per_token: float = 3.6

    # --- Memory features (each costs an extra model call per turn) -------
    scene_tracking: bool = True
    fact_extraction: bool = True
    fact_extraction_every: int = 2  # run every N user turns
    memory_top_k: int = 8

    # --- Embeddings for long-term memory (optional) ----------------------
    # Point at any OpenAI-compatible /v1/embeddings endpoint, e.g. a second
    # llama.cpp server running a small embedding model on CPU. Empty = use
    # keyword matching instead.
    embed_base_url: str = ""
    embed_api_key: str = "none"
    embed_model: str = "embed"

    # --- Backups --------------------------------------------------------------
    backup_enabled: bool = True
    backup_keep: int = 7  # days
    # Default: <data_dir>/backups. A different drive protects against disk failure.
    backup_dir: Path | None = None

    # --- Companion mode ----------------------------------------------------
    timezone: str = "Asia/Singapore"  # the character's "real" clock in companion mode
    proactive_enabled: bool = False
    proactive_check_minutes: int = 15

    @property
    def db_path(self) -> Path:
        return self.data_dir / "companion.db"


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    s.data_dir.mkdir(parents=True, exist_ok=True)
    return s

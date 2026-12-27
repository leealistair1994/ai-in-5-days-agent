"""Central configuration for the Expense Policy Concierge.

All runtime settings come from environment variables so that the same code
runs locally (Gemini API key + SQLite) and on Google Cloud (Vertex AI,
Cloud SQL, Secret Manager, Cloud Trace) without code changes.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
DATA_DIR = PACKAGE_DIR / "data"


def _env_bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


class TaskType(str, Enum):
    """Kinds of work the agent performs; each maps to a model tier."""

    ROUTING = "routing"
    EXTRACTION = "extraction"
    POLICY_REASONING = "policy_reasoning"
    CRITIQUE = "critique"
    SUMMARISATION = "summarisation"


@dataclass(frozen=True)
class ModelConfig:
    """Strategic model routing: cheap/fast models for simple work, a stronger
    model for multi-step policy reasoning."""

    fast_model: str = field(default_factory=lambda: os.getenv("FAST_MODEL", "gemini-3.5-flash"))
    reasoning_model: str = field(default_factory=lambda: os.getenv("REASONING_MODEL", "gemini-4-helium"))

    def for_task(self, task: TaskType) -> str:
        """Returns the model ID best suited to ``task``."""
        if task is TaskType.POLICY_REASONING:
            return self.reasoning_model
        return self.fast_model


@dataclass(frozen=True)
class Settings:
    """Runtime settings resolved from the environment."""

    app_name: str = "expense_concierge"
    models: ModelConfig = field(default_factory=ModelConfig)
    # Claims above this amount require explicit human approval.
    approval_threshold_gbp: float = field(
        default_factory=lambda: float(os.getenv("APPROVAL_THRESHOLD_GBP", "500"))
    )
    # Persistence.
    session_db_url: str = field(
        default_factory=lambda: os.getenv("SESSION_DB_URL", "sqlite+aiosqlite:///./.data/sessions.db")
    )
    knowledge_db_path: str = field(
        default_factory=lambda: os.getenv("KNOWLEDGE_DB_PATH", "./.data/knowledge.db")
    )
    # Context management.
    compaction_interval: int = field(default_factory=lambda: int(os.getenv("COMPACTION_INTERVAL", "6")))
    compaction_overlap: int = field(default_factory=lambda: int(os.getenv("COMPACTION_OVERLAP", "1")))
    invocations_to_keep: int = field(default_factory=lambda: int(os.getenv("INVOCATIONS_TO_KEEP", "10")))
    # Google Cloud integrations (all optional; off by default for local runs).
    gcp_project: str | None = field(default_factory=lambda: os.getenv("GOOGLE_CLOUD_PROJECT"))
    gcp_location: str = field(default_factory=lambda: os.getenv("GOOGLE_CLOUD_LOCATION", "global"))
    use_secret_manager: bool = field(default_factory=lambda: _env_bool("USE_SECRET_MANAGER"))
    use_cloud_dlp: bool = field(default_factory=lambda: _env_bool("USE_CLOUD_DLP"))
    use_cloud_trace: bool = field(default_factory=lambda: _env_bool("USE_CLOUD_TRACE"))
    use_vertex_memory_bank: bool = field(default_factory=lambda: _env_bool("USE_VERTEX_MEMORY_BANK"))
    agent_engine_id: str | None = field(default_factory=lambda: os.getenv("AGENT_ENGINE_ID"))
    console_traces: bool = field(default_factory=lambda: _env_bool("CONSOLE_TRACES"))
    log_level: str = field(default_factory=lambda: os.getenv("LOG_LEVEL", "INFO"))


settings = Settings()

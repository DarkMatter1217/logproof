"""Settings for LogProof, read from environment variables or a .env file."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# The project root that holds pyproject.toml
PROJECT_DIR = Path(__file__).resolve().parents[2]


DEFAULT_DATABASE_URL = "postgresql://logproof:logproof@localhost:5433/logproof"
DEFAULT_READER_DATABASE_URL = "postgresql://logproof_reader:reader@localhost:5433/logproof"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="LOGPROOF_", env_file=PROJECT_DIR / ".env", extra="ignore"
    )

    # Postgres. The app user can write; the reader user can only SELECT and
    # is what the checker uses to read evidence lines.
    # The defaults are the two users docker-compose.yml creates.
    database_url: str = DEFAULT_DATABASE_URL
    reader_database_url: str | None = None  # see db.reader_url()

    # Raw data is never committed (data/ is in .gitignore).
    data_dir: Path = PROJECT_DIR / "data" / "raw" / "HDFS_v1"
    # Optional s3://bucket/key of HDFS.log. When set, replay and ingest read the
    # raw log from S3 instead of data_dir (used on AWS).
    log_uri: str | None = None
    artifacts_dir: Path = PROJECT_DIR / "artifacts"
    # Optional s3://bucket/prefix holding a copy of artifacts_dir (used on AWS,
    # where the container starts without the trained files).
    artifacts_uri: str | None = None
    results_dir: Path = PROJECT_DIR / "results"

    # LLM provider: "ollama" for local development, "groq" or "cerebras" for
    # their free tiers during development, "bedrock" (Converse API) or
    # "bedrock-mantle" (OpenAI-compatible endpoint) for runs on Amazon Bedrock.
    llm_provider: str = "ollama"
    llm_model: str = "qwen3.5:9b"
    ollama_url: str = "http://localhost:11434"
    aws_region: str = "us-east-1"
    llm_temperature: float = 0.0
    llm_seed: int = 7
    llm_timeout_s: float = 300.0
    # API keys come from the environment or .env, never from the repo.
    groq_api_key: SecretStr | None = None
    cerebras_api_key: SecretStr | None = None
    # US dollars per million tokens, used only for the cost column of the
    # grounding report. Copy them from the provider's price page on the day of
    # the run. 0 means free (local Ollama, free tiers).
    llm_price_input_per_mtok: float = 0.0
    llm_price_output_per_mtok: float = 0.0

    seed: int = 7

    @property
    def log_path(self) -> Path:
        return self.data_dir / "HDFS.log"

    @property
    def log_source(self) -> str | Path:
        return self.log_uri or self.log_path

    @property
    def label_path(self) -> Path:
        return self.data_dir / "preprocessed" / "anomaly_label.csv"

    @property
    def loghub_templates_path(self) -> Path:
        return self.data_dir / "preprocessed" / "HDFS.log_templates.csv"

    @property
    def drain_state_path(self) -> Path:
        return self.artifacts_dir / "drain3_state.bin"


@lru_cache
def get_settings() -> Settings:
    return Settings()

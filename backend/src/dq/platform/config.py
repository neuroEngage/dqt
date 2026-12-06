"""Typed application configuration loaded from environment variables."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from dq.contracts.enums import Environment, ErrorCode


class ConfigError(Exception):
    """Raised when required environment settings are missing or invalid."""

    def __init__(self, errors: list[str]) -> None:
        self.code = ErrorCode.VALIDATION_ERROR
        self.errors = errors
        super().__init__("Configuration errors: " + "; ".join(errors))


class Settings(BaseSettings):
    """Application settings. All secrets use SecretStr so they never appear in repr/logs."""

    model_config = SettingsConfigDict(
        env_prefix="DQ_",
        extra="ignore",
        case_sensitive=True,
    )

    env: Environment = Environment.DEVELOPMENT
    metadata_db_url: SecretStr = Field(..., description="Metadata database URL")
    secret_keys: SecretStr = Field(..., description="Comma-separated Fernet keys, newest first")
    session_ttl_minutes: int = Field(default=480, ge=1, le=43200)
    max_upload_mb: int = Field(default=250, ge=1, le=2048)
    max_excel_upload_mb: int = Field(default=50, ge=1, le=500)
    data_dir: Path = Field(default=Path("./.dq_data"))
    test_pg_url: SecretStr | None = None
    job_runner: Literal["inline", "celery"] = "inline"
    broker_url: SecretStr | None = None
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173"])
    allow_private_hosts: bool = False
    max_query_rows: int = Field(default=10_000, ge=1, le=100_000)
    query_timeout_s: int = Field(default=30, ge=1, le=600)

    @field_validator("secret_keys")
    @classmethod
    def _validate_secret_keys(cls, v: SecretStr) -> SecretStr:
        raw = v.get_secret_value().strip()
        if not raw:
            raise ValueError("DQ_SECRET_KEYS must not be empty")
        keys = [k.strip() for k in raw.split(",") if k.strip()]
        if not keys:
            raise ValueError("DQ_SECRET_KEYS must contain at least one key")
        return v

    @field_validator("metadata_db_url")
    @classmethod
    def _validate_db_url(cls, v: SecretStr) -> SecretStr:
        if not v.get_secret_value().strip():
            raise ValueError("DQ_METADATA_DB_URL must not be empty")
        return v

    def parsed_secret_keys(self) -> list[str]:
        """Return individual Fernet keys (newest first)."""
        return [k.strip() for k in self.secret_keys.get_secret_value().split(",") if k.strip()]


def load_settings() -> Settings:
    """Load settings from environment, failing fast with a list of all errors."""
    try:
        return Settings()
    except ValidationError as exc:
        problems: list[str] = []
        for err in exc.errors():
            loc = ".".join(str(part) for part in err["loc"])
            env_name = f"DQ_{loc.upper()}" if loc else "DQ"
            problems.append(f"{env_name}: {err['msg']}")
        raise ConfigError(problems) from None

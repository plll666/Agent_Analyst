from functools import lru_cache

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Настройки backend, читаются из окружения."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = (
        "postgresql+asyncpg://agent_analyst:agent_analyst@localhost:5432/agent_analyst"
    )
    redis_url: str = "redis://localhost:6379/0"
    secret_key: str = "dev-secret-key-change-me-32-bytes"
    access_token_ttl_minutes: int = 60
    cookie_secure: bool = False
    deployment_env: str = "development"

    # Лимиты импорта требований (контракт спринта 3, раздел 2.1): фронт читает
    # их из GET .../requirement-imports/capabilities, поэтому значения здесь —
    # единственный источник истины.
    import_max_file_bytes: int = Field(default=10 * 1024 * 1024, gt=0)
    import_multipart_overhead_bytes: int = Field(default=64 * 1024, gt=0)
    import_max_text_chars: int = 200_000
    import_txt_encoding: str = "utf-8"
    # Распакованный объём DOCX и число записей архива: защита от «zip-бомбы»
    # и от разбора, который упирается не в лимит текста, а в лимит разбора.
    import_max_unpacked_bytes: int = 64 * 1024 * 1024
    import_max_archive_entries: int = 10_000
    pdf_max_pages: int = 200
    pdf_timeout_seconds: int = 30
    import_storage_dir: str = "data/requirement-imports"
    diagnostics_token: str | None = None
    project_max_active_runs: int = 3
    analysis_deadline_seconds: int = 900
    llm_max_concurrency: int = 4
    worker_lease_seconds: int = 45
    worker_heartbeat_seconds: int = 10
    storage_backend: str = "s3"
    s3_endpoint_url: str | None = None
    s3_region: str = "us-east-1"
    s3_bucket: str = "agent-analyst-artifacts"
    s3_access_key_id: str | None = None
    s3_secret_access_key: str | None = None
    s3_session_token: str | None = None
    s3_addressing_style: str = "path"
    s3_connect_timeout_seconds: int = 5
    s3_read_timeout_seconds: int = 30
    s3_max_attempts: int = 3
    llm_max_input_chars: int = 200_000

    @model_validator(mode="after")
    def validate_lease_intervals(self) -> "Settings":
        """Leave margin for heartbeat delay before expiring an attempt."""
        if (
            min(
                self.project_max_active_runs,
                self.analysis_deadline_seconds,
                self.llm_max_concurrency,
            )
            <= 0
        ):
            raise ValueError("Analysis limits must be positive")
        if (
            self.worker_heartbeat_seconds <= 0
            or self.worker_lease_seconds <= 2 * self.worker_heartbeat_seconds
        ):
            raise ValueError("Worker lease must exceed twice its positive heartbeat interval")
        return self

    def verify_deployment(self) -> None:
        """Refuse a service start with a missing signing key or insecure production cookies."""
        if len(self.secret_key) < 32 or self.secret_key.startswith("dev-secret-key"):
            raise ValueError("Set a random SECRET_KEY of at least 32 characters")
        if self.deployment_env == "production" and not self.cookie_secure:
            raise ValueError("Production requires COOKIE_SECURE=true and HTTPS")


@lru_cache
def get_settings() -> Settings:
    """Настройки один раз на процесс."""
    return Settings()

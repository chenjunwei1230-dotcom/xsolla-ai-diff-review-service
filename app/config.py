import time
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )

    version: str = "1.0.0"
    spec_version: str = "1.0"
    providers: list[str] = ["mock", "llm"]

    # Enforced limits & self-declaration limits
    max_payload_bytes: int = 1048576
    chunk_bytes: int = 65536
    max_concurrent_jobs: int = 4
    rate_limit_per_minute: int = 30

    # Database configuration
    database_url: str = "sqlite+aiosqlite:///./data/app.db"
    sqlite_busy_timeout: int = 5000

    # Authentication bearer token
    api_bearer_token: str = ""

    # LLM Provider configuration
    llm_api_key: str = ""
    llm_model: str = ""
    llm_base_url: str = "https://api.openai.com/v1"
    llm_timeout_seconds: float = 30.0

    # Monotonic clock anchor for uptime calculation
    startup_time: float = Field(default_factory=time.monotonic)

    def get_uptime_seconds(self) -> float:
        return max(0.0, time.monotonic() - self.startup_time)


settings = Settings()

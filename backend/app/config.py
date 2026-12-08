import os
from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "sqlite+aiosqlite:///./informer.db"
    secret_key: str
    poll_interval_minutes: int = 10
    github_token: str | None = None
    openai_api_key: str | None = None
    openai_model: str = "gpt-4.1-mini"
    ai_provider: Literal["openai", "ollama", "gemini"] = "openai"
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-2.5-flash"
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "llama3.2:3b"
    ai_timeout_seconds: int = Field(default=180, ge=10, le=600)

    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_user: str | None = None
    smtp_password: str | None = None
    smtp_from: str | None = None
    default_report_email: str | None = None

    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173",
                              "http://localhost:4173", "http://127.0.0.1:4173",
                              "http://localhost:3000", "http://127.0.0.1:3000"]

    deployment_mode: Literal["auto", "local", "vercel"] = "auto"
    firebase_project_id: str | None = None
    allowed_emails: str = ""
    cron_secret: str | None = None
    public_app_url: str | None = None

    @property
    def is_vercel(self) -> bool:
        if self.deployment_mode == "vercel":
            return True
        if self.deployment_mode == "local":
            return False
        return bool(os.environ.get("VERCEL"))

    @property
    def firebase_auth_enabled(self) -> bool:
        return bool(self.firebase_project_id and self.firebase_project_id.strip())

    @property
    def allowed_email_set(self) -> set[str]:
        return {e.strip().lower() for e in self.allowed_emails.split(",") if e.strip()}


@lru_cache
def get_settings() -> Settings:
    return Settings()

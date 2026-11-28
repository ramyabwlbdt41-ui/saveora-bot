from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


def normalize_db_url(url: str) -> str:
    """يحوّل روابط Postgres القياسية إلى صيغة asyncpg."""
    if url.startswith("postgres://"):
        url = "postgresql+asyncpg://" + url[len("postgres://"):]
    elif url.startswith("postgresql://"):
        url = "postgresql+asyncpg://" + url[len("postgresql://"):]
    # Neon يطلب SSL؛ asyncpg يفهم ssl=require
    return url.replace("sslmode=require", "ssl=require")


class Settings(BaseSettings):
    bot_token: str = ""
    mode: str = "polling"  # polling | webhook
    base_url: str = ""
    webhook_secret: str = "change-me"
    database_url: str = "sqlite+aiosqlite:///./qurra.db"
    port: int = 8080
    support_url: str = "https://t.me/telegram"
    channel_url: str = ""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def db_url(self) -> str:
        return normalize_db_url(self.database_url)

    @property
    def webhook_path(self) -> str:
        return "/webhook"

    @property
    def webhook_url(self) -> str:
        return f"{self.base_url.rstrip('/')}{self.webhook_path}"


settings = Settings()

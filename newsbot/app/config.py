from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on", "y"}


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def parse_usernames(raw: str) -> list[str]:
    """Accept @name, name, t.me/name and https://t.me/name."""
    result: list[str] = []
    for part in raw.replace("\n", ",").split(","):
        value = part.strip()
        if not value:
            continue
        value = value.replace("https://", "").replace("http://", "")
        value = value.replace("t.me/", "").replace("telegram.me/", "")
        value = value.strip().strip("/").lstrip("@")
        if not value or value.startswith("+") or value.startswith("joinchat"):
            continue
        if value not in result:
            result.append(value)
    return result


def parse_admin_ids(raw: str) -> set[int]:
    ids: set[int] = set()
    for part in raw.replace(";", ",").replace(" ", ",").split(","):
        part = part.strip()
        if part.isdigit():
            ids.add(int(part))
    return ids


@dataclass(slots=True)
class Config:
    bot_token: str
    target_channel: str
    admin_ids: set[int] = field(default_factory=set)
    seed_channels: list[str] = field(default_factory=list)

    dry_run: bool = True
    post_prefix: str = ""
    poll_interval_seconds: int = 20
    publish_grace_seconds: int = 20
    dedup_window_hours: int = 12
    dedup_threshold: float = 0.28
    max_media_mb: int = 45
    max_attempts: int = 12
    fetch_max_pages: int = 8

    rewrite_provider: str = "auto"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.1-flash-lite"
    gemini_models: list[str] = field(default_factory=list)
    groq_api_key: str = ""
    groq_model: str = "llama-3.3-70b-versatile"
    pollinations_model: str = "openai-fast"
    pollinations_min_interval: int = 45

    claim_code: str = ""

    db_path: Path = BASE_DIR / "data" / "bot.db"
    log_path: Path = BASE_DIR / "logs" / "bot.log"
    log_level: str = "INFO"

    def ensure_dirs(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)

    def validate(self) -> None:
        missing = []
        if not self.bot_token or self.bot_token == "PUT_BOT_TOKEN_HERE":
            missing.append("BOT_TOKEN")
        if not self.target_channel:
            missing.append("TARGET_CHANNEL")
        if missing:
            raise ValueError(f"Missing required configuration: {', '.join(missing)}")


def load_config() -> Config:
    db_path = Path(os.getenv("DB_PATH", "data/bot.db"))
    log_path = Path(os.getenv("LOG_PATH", "logs/bot.log"))
    if not db_path.is_absolute():
        db_path = BASE_DIR / db_path
    if not log_path.is_absolute():
        log_path = BASE_DIR / log_path

    cfg = Config(
        bot_token=os.getenv("BOT_TOKEN", "").strip(),
        target_channel=os.getenv("TARGET_CHANNEL", "").strip(),
        admin_ids=parse_admin_ids(os.getenv("ADMIN_IDS", "")),
        seed_channels=parse_usernames(os.getenv("SEED_CHANNELS", "")),
        dry_run=_env_bool("DRY_RUN", True),
        post_prefix=os.getenv("POST_PREFIX", ""),
        poll_interval_seconds=max(5, _env_int("POLL_INTERVAL_SECONDS", 20)),
        publish_grace_seconds=max(0, _env_int("PUBLISH_GRACE_SECONDS", 20)),
        dedup_window_hours=max(1, _env_int("DEDUP_WINDOW_HOURS", 12)),
        dedup_threshold=min(0.95, max(0.1, _env_float("DEDUP_THRESHOLD", 0.28))),
        max_media_mb=max(1, _env_int("MAX_MEDIA_MB", 45)),
        max_attempts=max(1, _env_int("MAX_ATTEMPTS", 12)),
        fetch_max_pages=max(1, _env_int("FETCH_MAX_PAGES", 8)),
        rewrite_provider=os.getenv("REWRITE_PROVIDER", "auto").strip().lower(),
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-3.1-flash-lite").strip(),
        gemini_models=[
            m.strip()
            for m in os.getenv(
                "GEMINI_MODELS",
                "gemini-3.1-flash-lite,gemini-flash-lite-latest,"
                "gemini-3.1-flash-lite-preview,gemini-3.7-flash",
            ).split(",")
            if m.strip()
        ],
        groq_api_key=os.getenv("GROQ_API_KEY", "").strip(),
        groq_model=os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile").strip(),
        pollinations_model=os.getenv("POLLINATIONS_MODEL", "openai-fast").strip(),
        pollinations_min_interval=max(
            10, _env_int("POLLINATIONS_MIN_INTERVAL", 45)
        ),
        claim_code=os.getenv("CLAIM_CODE", "").strip(),
        db_path=db_path,
        log_path=log_path,
        log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper(),
    )
    cfg.validate()
    cfg.ensure_dirs()
    return cfg

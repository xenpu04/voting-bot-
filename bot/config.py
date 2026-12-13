"""Validated runtime configuration.

All secrets and environment-specific IDs are loaded from environment variables.
No credential is stored in source control.
"""
from __future__ import annotations
import os
from dataclasses import dataclass
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()


def _int(name: str, default: int = 0) -> int:
    raw = os.getenv(name, str(default)).strip()
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc


def _float(name: str, default: float) -> float:
    raw = os.getenv(name, str(default)).strip()
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number") from exc


def _csv(name: str) -> tuple[str, ...]:
    return tuple(x.strip() for x in os.getenv(name, "").split(",") if x.strip())


@dataclass(frozen=True, slots=True)
class BotConfig:
    bot_token: str
    owner_id: int
    bot_admin_ids: frozenset[int]
    storage_chat_id: int
    required_channel: str
    voting_channel: str
    creator_webapp_url: str
    creator_api_url: str
    creator_event_ingest_key: str
    creator_outbox_path: str
    backup_encryption_key: str
    backup_dir: str
    backup_retention_count: int
    groq_api_keys: tuple[str, ...]
    payments_enabled: bool
    payment_provider: str
    manual_payment_instructions: str
    moderation_log_chat_id: int | None
    moderation_alert_chat_id: int | None
    display_timezone: str
    health_monitor_enabled: bool
    health_memory_percent_threshold: float
    health_disk_percent_threshold: float
    health_load_per_core_threshold: float
    health_alert_cooldown_seconds: int
    ai_moderation_timeout: float
    connect_timeout: float
    read_timeout: float
    proxy_url: str
    host: str
    port: int
    database_path: str
    allowed_updates: tuple[str, ...]

    @classmethod
    def from_env(cls) -> "BotConfig":
        owner_id = _int("OWNER_ID", 0)
        if owner_id <= 0:
            raise ValueError("OWNER_ID must be configured with the numeric Main Owner Telegram ID")
        admins: set[int] = set()
        for item in _csv("BOT_ADMIN_IDS"):
            if not item.isdigit():
                raise ValueError("BOT_ADMIN_IDS must contain numeric Telegram user IDs only")
            admins.add(int(item))
        groq = list(_csv("GROQ_API_KEYS"))
        # Backwards-compatible individual variables; no provider quota bypass.
        for index in range(1, 41):
            value = os.getenv(f"GROQ_API_KEY_{index}", "").strip()
            if value:
                groq.append(value)
        moderation_log = os.getenv("MODERATION_LOG_CHAT_ID", "").strip()
        moderation_alert = os.getenv("MODERATION_ALERT_CHAT_ID", "").strip()
        return cls(
            bot_token=os.getenv("BOT_TOKEN", "").strip(),
            owner_id=owner_id,
            bot_admin_ids=frozenset(admins),
            storage_chat_id=_int("STORAGE_CHAT_ID", owner_id),
            required_channel=os.getenv("REQUIRED_CHANNEL", "").strip(),
            voting_channel=os.getenv("VOTING_CHANNEL", "").strip(),
            creator_webapp_url=os.getenv("CREATOR_WEBAPP_URL", "").strip(),
            creator_api_url=os.getenv("CREATOR_API_URL", "").strip().rstrip("/"),
            creator_event_ingest_key=os.getenv("CREATOR_EVENT_INGEST_KEY", "").strip(),
            creator_outbox_path=os.getenv("CREATOR_OUTBOX_PATH", "runtime_cache/creator_outbox.sqlite3"),
            backup_encryption_key=os.getenv("BACKUP_ENCRYPTION_KEY", "").strip(),
            backup_dir=os.getenv("BACKUP_DIR", "runtime_cache/backups"),
            backup_retention_count=max(2, _int("BACKUP_RETENTION_COUNT", 10)),
            groq_api_keys=tuple(dict.fromkeys(groq)),
            payments_enabled=os.getenv("PAYMENTS_ENABLED", "false").lower() == "true",
            payment_provider=os.getenv("PAYMENT_PROVIDER", "Manual verification").strip(),
            manual_payment_instructions=os.getenv("MANUAL_PAYMENT_INSTRUCTIONS", "Contact the Owner for payment instructions.").strip(),
            moderation_log_chat_id=int(moderation_log) if moderation_log.lstrip("-").isdigit() else None,
            moderation_alert_chat_id=int(moderation_alert) if moderation_alert.lstrip("-").isdigit() else None,
            display_timezone=os.getenv("DISPLAY_TIMEZONE", "Asia/Kolkata").strip(),
            health_monitor_enabled=os.getenv("HEALTH_MONITOR_ENABLED", "true").lower() == "true",
            health_memory_percent_threshold=_float("HEALTH_MEMORY_PERCENT_THRESHOLD", 90.0),
            health_disk_percent_threshold=_float("HEALTH_DISK_PERCENT_THRESHOLD", 90.0),
            health_load_per_core_threshold=_float("HEALTH_LOAD_PER_CORE_THRESHOLD", 1.5),
            health_alert_cooldown_seconds=max(60, _int("HEALTH_ALERT_COOLDOWN_SECONDS", 1800)),
            ai_moderation_timeout=max(5.0, _float("AI_MODERATION_TIMEOUT", 18.0)),
            connect_timeout=max(5.0, _float("CONNECT_TIMEOUT", 15.0)),
            read_timeout=max(10.0, _float("READ_TIMEOUT", 25.0)),
            proxy_url=os.getenv("PROXY_URL", "").strip(),
            host=os.getenv("HOST", "0.0.0.0"),
            port=_int("PORT", 8080),
            database_path=os.getenv("DATABASE_PATH", "runtime_cache/snapshot.json"),
            allowed_updates=("message", "callback_query", "channel_post", "my_chat_member"),
        )


CONFIG = BotConfig.from_env()

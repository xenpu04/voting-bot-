"""
config.py
Central configuration loader. Reads all secrets from environment variables
(.env locally, Railway Variables in production). Never hard-code secrets here.
"""
import os
from dataclasses import dataclass
from dotenv import load_dotenv

load_dotenv()


def _required(name: str) -> str:
    val = os.getenv(name, "").strip()
    if not val:
        raise RuntimeError(
            f"Missing required environment variable: {name}. "
            f"Set it in your .env (local) or Railway Variables (production)."
        )
    return val


def _optional(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _env_float(name: str, default: float, *, minimum: float | None = None) -> float:
    """Read a numeric setting without making a typo fatal to bot startup."""
    try:
        value = float(_optional(name, str(default)))
    except (TypeError, ValueError):
        value = float(default)
    return max(minimum, value) if minimum is not None else value


def _env_int(name: str, default: int, *, minimum: int | None = None) -> int:
    """Read an integer setting and fall back safely on invalid input."""
    try:
        value = int(_optional(name, str(default)))
    except (TypeError, ValueError):
        value = int(default)
    return max(minimum, value) if minimum is not None else value


@dataclass(frozen=True)
class Config:
    bot_token: str
    owner_id: int
    storage_chat_id: int
    default_review_chat_id: int | None
    google_api_keys: list[str]
    groq_api_keys: list[str]
    payments_enabled: bool
    backup_encryption_key: str
    backup_dir: str
    backup_interval_hours: float
    backup_retention_count: int
    health_monitor_enabled: bool
    health_check_interval_seconds: int
    health_memory_percent_threshold: float
    health_disk_percent_threshold: float
    health_load_per_core_threshold: float
    health_alert_cooldown_seconds: int
    payment_provider: str
    payment_api_key: str
    payment_api_secret: str
    manual_payment_instructions: str
    required_channel: str
    voting_channel: str
    moderation_alert_chat_id: int | None
    moderation_log_chat_id: int | None
    premium_max_channels: int
    proxy_url: str | None
    connect_timeout: float
    read_timeout: float
    ai_moderation_timeout: float
    display_timezone: str
    creator_webapp_url: str
    creator_api_url: str
    creator_event_ingest_key: str
    creator_outbox_path: str


def _normalize_chat_ref(raw: str) -> str:
    """Accept '@name', 'name', or numeric chat id and return a Bot API reference."""
    raw = raw.strip()
    if not raw:
        return raw
    if raw.lstrip("-").isdigit():
        return raw
    return raw if raw.startswith("@") else f"@{raw}"


def load_config() -> Config:
    bot_token = _required("BOT_TOKEN")
    owner_id = int(_required("OWNER_ID"))
    storage_chat_id = int(_required("STORAGE_CHAT_ID"))

    review_raw = _optional("DEFAULT_REVIEW_CHAT_ID")
    default_review_chat_id = int(review_raw) if review_raw else None

    # Legacy Google key pool remains readable for compatibility, though Groq is
    # the current moderation provider used by the service layer.
    google_keys = []
    for i in range(1, 41):
        key = _optional(f"GOOGLE_API_KEY_{i}")
        if key:
            google_keys.append(key)

    groq_keys = []
    for i in range(1, 41):
        key = _optional(f"GROQ_API_KEY_{i}")
        if key:
            groq_keys.append(key)

    required_channel = _normalize_chat_ref(
        _optional("REQUIRED_CHANNEL_USERNAME", "TheNextLevelOfficial")
    )
    voting_channel = _normalize_chat_ref(_optional("VOTING_CHANNEL_ID", "")) or required_channel

    mod_alert_raw = _optional("MODERATION_ALERT_CHAT_ID")
    moderation_alert_chat_id = int(mod_alert_raw) if mod_alert_raw else default_review_chat_id
    moderation_log_raw = _optional("MODERATION_LOG_CHAT_ID") or mod_alert_raw
    moderation_log_chat_id = int(moderation_log_raw) if moderation_log_raw else None

    try:
        premium_max_channels = int(_optional("PREMIUM_MAX_CHANNELS", "10"))
    except ValueError:
        premium_max_channels = 10

    proxy_url = _optional("PROXY_URL") or None
    connect_timeout = _env_float("CONNECT_TIMEOUT", 20.0, minimum=1.0)
    read_timeout = _env_float("READ_TIMEOUT", 20.0, minimum=1.0)
    ai_moderation_timeout = _env_float("AI_MODERATION_TIMEOUT_SECONDS", 8.0, minimum=1.0)
    display_timezone = _optional("DISPLAY_TIMEZONE", "UTC") or "UTC"

    return Config(
        bot_token=bot_token,
        owner_id=owner_id,
        storage_chat_id=storage_chat_id,
        default_review_chat_id=default_review_chat_id,
        google_api_keys=google_keys,
        groq_api_keys=groq_keys,
        payments_enabled=_optional("PAYMENTS_ENABLED", "false").lower() in {"1", "true", "yes", "on"},
        backup_encryption_key=_optional("BACKUP_ENCRYPTION_KEY"),
        backup_dir=_optional("BACKUP_DIR", "runtime_cache/backups") or "runtime_cache/backups",
        backup_interval_hours=_env_float("BACKUP_INTERVAL_HOURS", 6.0, minimum=1.0),
        backup_retention_count=_env_int("BACKUP_RETENTION_COUNT", 10, minimum=2),
        health_monitor_enabled=_optional("HEALTH_MONITOR_ENABLED", "true").lower() in {"1", "true", "yes", "on"},
        health_check_interval_seconds=_env_int("HEALTH_CHECK_INTERVAL_SECONDS", 300, minimum=60),
        health_memory_percent_threshold=_env_float("HEALTH_MEMORY_PERCENT_THRESHOLD", 90.0, minimum=0.0),
        health_disk_percent_threshold=_env_float("HEALTH_DISK_PERCENT_THRESHOLD", 90.0, minimum=0.0),
        health_load_per_core_threshold=_env_float("HEALTH_LOAD_PER_CORE_THRESHOLD", 1.5, minimum=0.0),
        health_alert_cooldown_seconds=_env_int("HEALTH_ALERT_COOLDOWN_SECONDS", 1800, minimum=300),
        payment_provider=_optional("PAYMENT_PROVIDER", "MANUAL"),
        payment_api_key=_optional("PAYMENT_API_KEY"),
        payment_api_secret=_optional("PAYMENT_API_SECRET"),
        manual_payment_instructions=_optional(
            "MANUAL_PAYMENT_INSTRUCTIONS",
            "Contact the giveaway host for payment instructions.",
        ),
        required_channel=required_channel,
        voting_channel=voting_channel,
        moderation_alert_chat_id=moderation_alert_chat_id,
        moderation_log_chat_id=moderation_log_chat_id,
        premium_max_channels=premium_max_channels,
        proxy_url=proxy_url,
        connect_timeout=connect_timeout,
        read_timeout=read_timeout,
        ai_moderation_timeout=ai_moderation_timeout,
        display_timezone=display_timezone,
        creator_webapp_url=_optional("CREATOR_WEBAPP_URL"),
        creator_api_url=_optional("CREATOR_API_URL").rstrip("/"),
        creator_event_ingest_key=_optional("CREATOR_EVENT_INGEST_KEY"),
        creator_outbox_path=_optional("CREATOR_OUTBOX_PATH", "runtime_cache/creator_outbox.sqlite3"),
    )


CONFIG = load_config()

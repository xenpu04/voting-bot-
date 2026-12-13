"""Typed settings loaded from environment variables."""
from __future__ import annotations

import os
from dataclasses import dataclass


def parse_owner_ids(raw: str) -> tuple[int, ...]:
    """Parse comma-separated numeric Telegram user IDs."""
    values: list[int] = []
    for part in raw.split(','):
        value = part.strip()
        if not value:
            continue
        if not value.isdigit():
            raise ValueError("OWNER_IDS must contain comma-separated numeric Telegram IDs.")
        values.append(int(value))
    return tuple(dict.fromkeys(values))


@dataclass(frozen=True, slots=True)
class Settings:
    bot_token: str
    bot_username: str
    owner_ids: tuple[int, ...]
    database_path: str
    timezone: str
    log_level: str
    payments_enabled: bool
    allow_public_connect: bool
    official_channel_url: str
    support_url: str

    @classmethod
    def from_env(cls) -> 'Settings':
        """Read settings without printing secret values."""
        return cls(
            bot_token=os.getenv('BOT_TOKEN', '').strip(),
            bot_username=os.getenv('BOT_USERNAME', '').strip().lstrip('@'),
            owner_ids=parse_owner_ids(os.getenv('OWNER_IDS', '')),
            database_path=os.getenv('DATABASE_PATH', '/data/voting_bot.sqlite3').strip(),
            timezone=os.getenv('TIMEZONE', 'UTC').strip() or 'UTC',
            log_level=os.getenv('LOG_LEVEL', 'INFO').strip().upper(),
            payments_enabled=os.getenv('PAYMENTS_ENABLED', 'false').lower() == 'true',
            allow_public_connect=os.getenv('ALLOW_PUBLIC_CONNECT', 'false').lower() == 'true',
            official_channel_url=os.getenv('OFFICIAL_CHANNEL_URL', '').strip(),
            support_url=os.getenv('SUPPORT_URL', '').strip(),
        )

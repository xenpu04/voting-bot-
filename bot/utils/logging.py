"""Structured, secret-conscious logging configuration."""
from __future__ import annotations
import logging
import os


class SecretRedactionFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        text = record.getMessage()
        for name in ("BOT_TOKEN", "GROQ_API_KEY", "BACKUP_ENCRYPTION_KEY", "CREATOR_EVENT_INGEST_KEY"):
            value = os.getenv(name, "")
            if value and value in text:
                text = text.replace(value, "[REDACTED]")
        record.msg = text
        record.args = ()
        return True


def setup_logging() -> None:
    level = os.getenv("LOG_LEVEL", "INFO").upper()
    handler = logging.StreamHandler()
    handler.addFilter(SecretRedactionFilter())
    handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s"))
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)

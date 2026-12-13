"""Last-resort guard for text the bot sends to Telegram.

This reuses the same locally loaded, high-confidence severe-name rules used
for participant display names. It is intentionally conservative: if a bot
message/caption contains one of those exact prohibited category phrases, the
whole message is replaced with a neutral notice instead of echoing the phrase.
Private STORAGE_RECORD messages are exempt because they are the machine-readable
persistence layer and must remain intact for recovery/audit purposes.
"""
from __future__ import annotations

STORAGE_PREFIX = "<b>STORAGE_RECORD</b>"
BLOCK_NOTICE = "⚠️ This message was withheld by the content filter."
_name_filter = None


def configure_outgoing_name_filter(name_filter) -> None:
    global _name_filter
    _name_filter = name_filter


def sanitize_outgoing_text(value):
    """Return safe Telegram text/caption; never return matched policy wording."""
    if not isinstance(value, str) or value.startswith(STORAGE_PREFIX):
        return value
    if _name_filter is None:
        return value
    try:
        if _name_filter.severe_name_match(value):
            return BLOCK_NOTICE
    except Exception:
        # The output guard must never prevent unrelated bot functionality.
        return value
    return value

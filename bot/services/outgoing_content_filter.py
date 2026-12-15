"""Fail-closed last-resort guard for text the bot sends to Telegram.

Only high-confidence, contextually promotional prohibited phrases are
withheld. When the local policy engine is unavailable or errors, outgoing
user-visible copy is replaced by a neutral notice. Private STORAGE_RECORD
payloads remain byte-exact for persistence and recovery.
"""
from __future__ import annotations

STORAGE_PREFIX = "<b>STORAGE_RECORD</b>"
BLOCK_NOTICE = "⚠️ This message was withheld by the content filter."
_name_filter = None


def configure_outgoing_name_filter(name_filter) -> None:
    global _name_filter
    _name_filter = name_filter


def sanitize_outgoing_text(value):
    """Return checked text or a neutral notice; never echo blocked wording."""
    if not isinstance(value, str) or value.startswith(STORAGE_PREFIX):
        return value

    policy = _name_filter
    if policy is None:
        return BLOCK_NOTICE

    try:
        # A promotional/trade context is required for the severe phrase
        # rules. This avoids suppressing neutral educational references.
        matcher = getattr(policy, "severe_trade_match", None)
        if matcher is None:
            return BLOCK_NOTICE
        if matcher(value):
            return BLOCK_NOTICE
    except Exception:
        # A policy-check failure must never pass unchecked outbound text.
        return BLOCK_NOTICE
    return value

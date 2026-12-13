"""Telegram message editing helpers that suppress only safe no-op errors."""
from __future__ import annotations
from telegram.error import BadRequest


def current_html(message) -> str:
    if message is None:
        return ""
    return message.text_html or message.caption_html or message.text or message.caption or ""


async def safe_edit(query, text: str, **kwargs):
    try:
        return await query.edit_message_text(text=text, **kwargs)
    except BadRequest as exc:
        if "message is not modified" in str(exc).lower():
            return None
        raise

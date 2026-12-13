"""Bot wrapper that retries only oversized optional inline keyboards."""
from __future__ import annotations
import logging
from telegram import Bot
from telegram.error import BadRequest

logger = logging.getLogger("emoji_bot")
_OUTBOUND_NAME_FILTER = None


def set_outbound_name_filter(name_filter) -> None:
    global _OUTBOUND_NAME_FILTER
    _OUTBOUND_NAME_FILTER = name_filter


class PremiumEmojiBot(Bot):
    async def _with_markup_fallback(self, method_name: str, *args, **kwargs):
        method = getattr(super(), method_name)
        try:
            return await method(*args, **kwargs)
        except BadRequest as exc:
            if "reply markup is too long" not in str(exc).lower() or kwargs.get("reply_markup") is None:
                raise
            logger.warning("Telegram rejected an optional oversized keyboard; retrying message without markup")
            kwargs = dict(kwargs)
            kwargs.pop("reply_markup", None)
            return await method(*args, **kwargs)

    async def send_message(self, *args, **kwargs):
        return await self._with_markup_fallback("send_message", *args, **kwargs)

    async def send_photo(self, *args, **kwargs):
        return await self._with_markup_fallback("send_photo", *args, **kwargs)

    async def send_video(self, *args, **kwargs):
        return await self._with_markup_fallback("send_video", *args, **kwargs)

    async def edit_message_text(self, *args, **kwargs):
        return await self._with_markup_fallback("edit_message_text", *args, **kwargs)

    async def edit_message_caption(self, *args, **kwargs):
        return await self._with_markup_fallback("edit_message_caption", *args, **kwargs)

    async def edit_message_reply_markup(self, *args, **kwargs):
        return await self._with_markup_fallback("edit_message_reply_markup", *args, **kwargs)

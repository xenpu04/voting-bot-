"""Private Owner and redacted shared moderation notifications."""
from __future__ import annotations
import logging
from telegram import Bot
from telegram.error import TelegramError
from utils.formatting import esc

logger = logging.getLogger("moderation_event_notifier")


class ModerationEventNotifier:
    def __init__(self, bot: Bot, owner_id: int, shared_log_chat_id: int | None, timezone: str = "UTC"):
        self.bot = bot
        self.owner_id = int(owner_id)
        self.shared_log_chat_id = int(shared_log_chat_id) if shared_log_chat_id is not None else None
        self.timezone = timezone

    async def _send(self, chat_id: int, text: str):
        try:
            await self.bot.send_message(chat_id=chat_id, text=text, parse_mode="HTML")
        except TelegramError:
            logger.info("Moderation notification could not be delivered to destination")

    async def notify_name_rejection(self, user, giveaway_id: str, giveaway_title: str, category: str, submitted_name: str, severity: str):
        owner_text = (
            "🛡 <b>NAME MODERATION EVENT</b>\n\n"
            f"Giveaway: <b>{esc(giveaway_title)}</b>\n"
            f"Giveaway ID: <code>{esc(giveaway_id)}</code>\n"
            f"Submitted name: <code>{esc(submitted_name[:120])}</code>\n"
            f"Participant ID: <code>{int(user.id)}</code>\n"
            f"Category: {esc(category)}\nSeverity: {esc(severity)}"
        )
        shared_text = (
            "🛡 <b>NAME MODERATION EVENT</b>\n\n"
            f"Giveaway: <b>{esc(giveaway_title)}</b>\n"
            f"Giveaway ID: <code>{esc(giveaway_id)}</code>\n"
            "Participant: Hidden · Main Owner only\n"
            f"Account reference: <code>••••{str(abs(int(user.id)))[-4:].zfill(4)}</code>\n"
            f"Category: {esc(category)}\nSeverity: {esc(severity)}"
        )
        await self._send(self.owner_id, owner_text)
        if self.shared_log_chat_id and self.shared_log_chat_id != self.owner_id:
            await self._send(self.shared_log_chat_id, shared_text)

    async def notify_name_manual_review(self, user, giveaway_id: str, giveaway_title: str, submitted_name: str, category: str):
        await self.notify_name_rejection(user, giveaway_id, giveaway_title, category, submitted_name, "MANUAL REVIEW")

    async def notify_manual_name_rejection(self, telegram_id: int, giveaway_id: str, giveaway_title: str, submitted_name: str):
        class UserProxy:
            id = int(telegram_id)
        await self.notify_name_rejection(UserProxy(), giveaway_id, giveaway_title, "Manual rejection", submitted_name, "REJECTED")

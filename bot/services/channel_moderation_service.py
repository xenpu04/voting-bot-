"""Opt-in AI scanning for channel posts connected by their owner."""
from __future__ import annotations
import logging
from config import CONFIG
from storage.record_manager import RecordManager
from services.name_filter import NameFilter
from services.ai_moderation import AiModerationService, Classification
from services.image_moderation import ImageModerationService
from services.premium_service import PremiumService

logger = logging.getLogger("channel_moderation")


class ChannelModerationService:
    def __init__(self, records: RecordManager, name_filter: NameFilter, ai: AiModerationService,
                 alert_chat_id: int | None, image_moderation: ImageModerationService | None = None,
                 premium_service: PremiumService | None = None):
        self.records = records
        self.name_filter = name_filter
        self.ai = ai
        self.alert_chat_id = alert_chat_id
        self.image_moderation = image_moderation
        self.premium_service = premium_service

    async def is_moderation_enabled(self, chat_id: int) -> bool:
        record = await self.records.find_one("CHANNEL_MODERATION", chat_id=int(chat_id))
        if record is not None:
            return bool(record.data.get("enabled", False))
        return False

    async def set_moderation_enabled(self, chat_id: int, enabled: bool, is_bootstrap: bool = False) -> bool:
        if not is_bootstrap:
            channel = await self.records.find_one("CHANNEL", chat_id=int(chat_id))
            if channel is None or channel.status != "active":
                return False
        record = await self.records.find_one("CHANNEL_MODERATION", chat_id=int(chat_id))
        if record is None:
            await self.records.save("CHANNEL_MODERATION", {
                "chat_id": int(chat_id), "enabled": bool(enabled), "bootstrap": bool(is_bootstrap),
            })
        else:
            await self.records.update(record.id, data={"enabled": bool(enabled), "bootstrap": bool(is_bootstrap)})
        return True

    async def channel_owner_has_premium(self, chat_id: int) -> bool:
        if self.premium_service is None:
            return False
        channel = await self.records.find_one("CHANNEL", chat_id=int(chat_id))
        if channel is None:
            return False
        return await self.premium_service.is_active(int(channel.data.get("owner_id", 0)))

    async def evaluate_channel_post(self, chat_id: int, message_id: int, text: str, sender_id: int | None):
        if self.name_filter.is_blocked(text):
            return {"chat_id": chat_id, "message_id": message_id, "category": "local_filter"}
        classification, reason = await self.ai.classify_text(text)
        if classification in (Classification.REJECT, Classification.SEVERE_REJECT, Classification.PERMANENT_BAN):
            return {"chat_id": chat_id, "message_id": message_id, "category": "policy_violation", "reason": reason, "sender_id": sender_id}
        if classification in (Classification.SUSPICIOUS, Classification.UNCERTAIN):
            return {"chat_id": chat_id, "message_id": message_id, "category": "manual_review", "reason": reason, "sender_id": sender_id}
        return None

    async def evaluate_channel_photo(self, chat_id: int, message_id: int, file_id: str, sender_id: int | None):
        if self.image_moderation is None:
            return None
        classification, reason = await self.image_moderation.classify_photo(file_id)
        if classification == Classification.SAFE:
            return None
        return {
            "chat_id": chat_id, "message_id": message_id, "category": "photo_review",
            "reason": reason, "sender_id": sender_id, "file_id": file_id,
            "classification": classification.value,
        }

    async def send_alert(self, bot, alert: dict):
        if self.alert_chat_id is None:
            return
        from utils.formatting import esc
        category = esc(alert.get("category", "review"))
        reason = esc(alert.get("reason", "Manual review required"))
        try:
            await bot.send_message(
                chat_id=self.alert_chat_id,
                text=(
                    "🛡 <b>CHANNEL MODERATION ALERT</b>\n\n"
                    f"Category: <b>{category}</b>\n"
                    f"Reason: {reason}\n"
                    f"Channel: <code>{int(alert['chat_id'])}</code>\n"
                    f"Message reference: <code>{int(alert['message_id'])}</code>\n"
                    "Participant identity is not included in shared alerts."
                ),
                parse_mode="HTML",
            )
        except Exception:
            logger.warning("Could not send channel moderation alert")

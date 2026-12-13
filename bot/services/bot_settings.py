"""Persistent owner-controlled presentation settings for the bot."""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from storage.record_manager import RecordManager
from utils import premium_emoji


class BotSettingsService:
    PREMIUM_EMOJI_KEY = "premium_emoji_enabled"
    DEFAULT_PREMIUM_EMOJI_ENABLED = True
    MAINTENANCE_KEY = "maintenance_enabled"

    def __init__(self, records: RecordManager):
        self.records = records
        self._premium_emoji_enabled = self.DEFAULT_PREMIUM_EMOJI_ENABLED
        self._maintenance_enabled = False

    @property
    def premium_emoji_enabled(self) -> bool:
        return self._premium_emoji_enabled

    async def load(self) -> bool:
        """Restore settings; absent setting retains the historical ON default."""
        record = await self.records.find_one("CONFIG", key=self.PREMIUM_EMOJI_KEY)
        if record is not None:
            self._premium_emoji_enabled = bool(
                record.data.get("enabled", self.DEFAULT_PREMIUM_EMOJI_ENABLED)
            )
        else:
            self._premium_emoji_enabled = self.DEFAULT_PREMIUM_EMOJI_ENABLED
        self._maintenance_enabled = False
        premium_emoji.set_premium_emojis_enabled(self._premium_emoji_enabled)
        maintenance = await self.records.find_one("CONFIG", key=self.MAINTENANCE_KEY)
        self._maintenance_enabled = bool(maintenance.data.get("enabled", False)) if maintenance else False
        return self._premium_emoji_enabled

    async def set_premium_emoji_enabled(self, enabled: bool) -> bool:
        """Persist the preference before changing the live rendering switch."""
        enabled = bool(enabled)
        record = await self.records.find_one("CONFIG", key=self.PREMIUM_EMOJI_KEY)
        data = {"key": self.PREMIUM_EMOJI_KEY, "enabled": enabled}
        if record is None:
            await self.records.save("CONFIG", data, status="active")
        else:
            await self.records.update(record.id, data=data, status="active")
        self._premium_emoji_enabled = enabled
        premium_emoji.set_premium_emojis_enabled(enabled)
        return self._premium_emoji_enabled

    @property
    def maintenance_enabled(self) -> bool:
        return self._maintenance_enabled

    async def set_maintenance_enabled(self, enabled: bool) -> bool:
        enabled = bool(enabled)
        record = await self.records.find_one("CONFIG", key=self.MAINTENANCE_KEY)
        data = {"key": self.MAINTENANCE_KEY, "enabled": enabled}
        if record is None:
            await self.records.save("CONFIG", data, status="active")
        else:
            await self.records.update(record.id, data=data, status="active")
        self._maintenance_enabled = enabled
        return enabled

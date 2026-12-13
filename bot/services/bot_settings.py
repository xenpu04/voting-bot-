"""Persisted Owner-controlled Bot settings."""
from __future__ import annotations
from storage.record_manager import RecordManager


class BotSettingsService:
    def __init__(self, records: RecordManager):
        self.records = records
        self._record = None
        self.premium_emoji_enabled = False
        self.maintenance_enabled = False

    async def load(self) -> None:
        self._record = await self.records.find_one("CONFIG", key="bot_settings")
        if self._record is not None:
            self.premium_emoji_enabled = bool(self._record.data.get("premium_emoji_enabled", False))
            self.maintenance_enabled = bool(self._record.data.get("maintenance_enabled", False))

    async def _persist(self) -> None:
        data = {
            "key": "bot_settings",
            "premium_emoji_enabled": self.premium_emoji_enabled,
            "maintenance_enabled": self.maintenance_enabled,
        }
        if self._record is None:
            self._record = await self.records.save("CONFIG", data)
        else:
            self._record = await self.records.update(self._record.id, data=data)

    async def set_premium_emoji_enabled(self, enabled: bool) -> None:
        self.premium_emoji_enabled = bool(enabled)
        await self._persist()

    async def set_maintenance_enabled(self, enabled: bool) -> None:
        self.maintenance_enabled = bool(enabled)
        await self._persist()

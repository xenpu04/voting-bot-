"""Persistent, bot-wide user bans stored through the existing record store.

A ban is keyed by Telegram user ID, not username or display name, and is
restored from the persistent snapshot on startup. The triggering display name
is deliberately not copied into the ban record.
"""
from __future__ import annotations

from storage.record_manager import RecordManager


class PersistentUserBanService:
    RECORD_TYPE = "USER_BAN"
    PERMANENT_STATUS = "permanent"

    def __init__(self, records: RecordManager, exempt_user_ids: set[int] | None = None):
        self.records = records
        self.exempt_user_ids = set(exempt_user_ids or set())
        self._banned_user_ids: set[int] = set()

    async def load(self) -> int:
        """Restore permanent bans from the record store after storage boot."""
        banned_records = await self.records.list(self.RECORD_TYPE, status=self.PERMANENT_STATUS)
        restored: set[int] = set()
        for record in banned_records:
            try:
                user_id = int(record.data["telegram_id"])
            except (KeyError, TypeError, ValueError):
                continue
            if user_id not in self.exempt_user_ids:
                restored.add(user_id)
        self._banned_user_ids = restored
        return len(self._banned_user_ids)

    def is_banned(self, telegram_id: int) -> bool:
        return int(telegram_id) not in self.exempt_user_ids and int(telegram_id) in self._banned_user_ids

    async def ban_user(self, telegram_id: int, reason_code: str) -> bool:
        """Persist a permanent ban. Returns False only for exempt users."""
        user_id = int(telegram_id)
        if user_id in self.exempt_user_ids:
            return False

        await self.records.save_if_unique(
            self.RECORD_TYPE,
            unique_fields={"telegram_id": user_id},
            data={
                "telegram_id": user_id,
                "reason_code": reason_code,
                "source": "display_name_moderation",
                "permanent": True,
            },
            status=self.PERMANENT_STATUS,
        )
        self._banned_user_ids.add(user_id)
        return True

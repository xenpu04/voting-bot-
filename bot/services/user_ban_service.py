"""Persistent, explicit owner-managed bot-wide user bans.

A ban is keyed only by Telegram's numeric user ID. It is never triggered by
participant-name moderation. The configured main Owner ID is always exempt.
"""
from __future__ import annotations

from storage.record_manager import RecordManager


class PersistentUserBanService:
    RECORD_TYPE = "USER_BAN"
    PERMANENT_STATUS = "permanent"
    REVOKED_STATUS = "revoked"

    def __init__(self, records: RecordManager, exempt_user_ids: set[int] | None = None):
        self.records = records
        self.exempt_user_ids = {int(value) for value in (exempt_user_ids or set())}
        self._banned_user_ids: set[int] = set()

    async def load(self) -> int:
        """Restore active owner-issued bans after storage boot."""
        banned_records = await self.records.list(self.RECORD_TYPE, status=self.PERMANENT_STATUS)
        restored: set[int] = set()
        for record in banned_records:
            # Only explicit main-Owner actions may become account-wide bot
            # restrictions. Legacy moderation-origin records are ignored
            # during restore so a display-name verdict can never re-ban.
            if record.data.get("source") != "owner_action":
                continue
            try:
                user_id = int(record.data["telegram_id"])
            except (KeyError, TypeError, ValueError):
                continue
            if user_id not in self.exempt_user_ids:
                restored.add(user_id)
        self._banned_user_ids = restored
        return len(self._banned_user_ids)

    def is_banned(self, telegram_id: int) -> bool:
        user_id = int(telegram_id)
        return user_id not in self.exempt_user_ids and user_id in self._banned_user_ids

    async def ban_user(
        self,
        telegram_id: int,
        reason_code: str,
        *,
        actor_id: int | None = None,
    ) -> bool:
        """Persist an explicit owner action. Returns False only for exempt IDs."""
        user_id = int(telegram_id)
        if user_id in self.exempt_user_ids:
            return False

        reason = str(reason_code or "unspecified").strip()[:80] or "unspecified"
        data = {
            "telegram_id": user_id,
            "reason_code": reason,
            "source": "owner_action",
            "actor_telegram_id": int(actor_id) if actor_id is not None else None,
            "permanent": True,
        }
        existing = await self.records.find_one(self.RECORD_TYPE, telegram_id=user_id)
        if existing is not None:
            await self.records.update(existing.id, status=self.PERMANENT_STATUS, data=data)
        else:
            record, created = await self.records.save_if_unique(
                self.RECORD_TYPE,
                unique_fields={"telegram_id": user_id},
                data=data,
                status=self.PERMANENT_STATUS,
            )
            if not created:
                await self.records.update(record.id, status=self.PERMANENT_STATUS, data=data)
        self._banned_user_ids.add(user_id)
        return True

    async def unban_user(
        self,
        telegram_id: int,
        *,
        actor_id: int | None = None,
        reason_code: str = "owner_restore",
    ) -> bool:
        """Revoke a stored ban and immediately restore this bot's access."""
        user_id = int(telegram_id)
        if user_id in self.exempt_user_ids:
            return False

        existing = await self.records.find_one(self.RECORD_TYPE, telegram_id=user_id)
        if existing is None:
            self._banned_user_ids.discard(user_id)
            return False

        await self.records.update(
            existing.id,
            status=self.REVOKED_STATUS,
            data={
                "revoked_by": int(actor_id) if actor_id is not None else None,
                "revoked_reason": str(reason_code or "owner_restore").strip()[:80],
                "permanent": False,
            },
        )
        self._banned_user_ids.discard(user_id)
        return True

"""
services/audit_service.py
Every important state change gets an AUDIT record. Never store secrets here.
"""
from __future__ import annotations
from typing import Any
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from storage.record_manager import RecordManager


class AuditService:
    def __init__(self, records: RecordManager):
        self.records = records

    async def log(
        self,
        action: str,
        actor_id: int,
        giveaway_id: str | None = None,
        details: dict[str, Any] | None = None,
    ):
        return await self.records.save(
            "AUDIT",
            {
                "action": action,
                "actor_id": actor_id,
                "giveaway_id": giveaway_id,
                "details": details or {},
            },
        )

    async def for_giveaway(self, giveaway_id: str):
        return await self.records.find("AUDIT", giveaway_id=giveaway_id)

    async def global_log(self, limit: int = 50):
        all_logs = await self.records.list("AUDIT")
        return all_logs[-limit:]

    async def security_log(self, limit: int = 30):
        """Return recent security/administration events without secret values."""
        security_actions = (
            "bot_admin_granted", "bot_admin_revoked", "payment_admin_granted",
            "payment_admin_revoked", "maintenance_mode_enabled", "maintenance_mode_disabled",
            "premium_emoji_enabled", "premium_emoji_disabled", "backup_created",
            "backup_restored", "backup_restore_failed",
            "participant_severe_name_rejected", "participant_manual_approve",
            "participant_manual_reject",
        )
        logs = await self.records.find("AUDIT")
        filtered = [r for r in logs if r.data.get("action") in security_actions]
        return filtered[-max(1, min(int(limit), 100)):]

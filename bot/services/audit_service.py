"""Append-only application audit events."""
from __future__ import annotations
class AuditService:
    def __init__(self,records): self.records=records
    async def log(self,action,actor_id,giveaway_id=None,details=None):
        return await self.records.save("AUDIT",{"action":action,"actor_id":int(actor_id),"giveaway_id":giveaway_id,"details":details or {}})
    async def for_giveaway(self,giveaway_id): return await self.records.find("AUDIT",giveaway_id=giveaway_id)
    async def global_log(self,limit=50): return (await self.records.list("AUDIT"))[-limit:]
    async def security_log(self,limit=30):
        relevant={"bot_admin_granted","bot_admin_revoked","payment_admin_granted","payment_admin_revoked","maintenance_mode_enabled","maintenance_mode_disabled","backup_created","backup_restored","participant_manual_approve","participant_manual_reject"}
        rows=await self.records.list("AUDIT")
        return [r for r in rows if r.data.get("action") in relevant][-limit:]

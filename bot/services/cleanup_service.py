"""Retention cleanup for ended giveaways only; never deletes active campaigns."""
from __future__ import annotations
import time
RELATED=("PARTICIPANT","VOTE","MANUAL_VOTE","CONTESTANT_PUBLISH","AUDIT")
class CleanupService:
    def __init__(self,records): self.records=records
    async def sweep_expired_giveaways(self,now=None):
        now=now or time.time(); removed=0
        for g in await self.records.list("GIVEAWAY",status="ENDED"):
            ended=float(g.data.get("ended_at",0))
            if not ended or now-ended<3*86400: continue
            for type_ in RELATED:
                for rec in await self.records.find(type_,giveaway_id=g.id):
                    await self.records.delete(rec.id); removed+=1
            await self.records.delete(g.id)
        return {"deleted":removed}

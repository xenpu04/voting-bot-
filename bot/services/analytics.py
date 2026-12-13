"""Aggregated per-campaign and Owner analytics."""
from __future__ import annotations
import time
class AnalyticsService:
    def __init__(self,records): self.records=records
    async def giveaway_stats(self,giveaway_id):
        p=await self.records.find("PARTICIPANT",giveaway_id=giveaway_id)
        v=await self.records.find("VOTE",giveaway_id=giveaway_id)
        m=await self.records.find("MANUAL_VOTE",giveaway_id=giveaway_id)
        return {"participants":len(p),"approved":sum(x.status=="approved" for x in p),
          "rejected":sum(x.status=="rejected" for x in p),"pending_review":sum(x.status=="pending_review" for x in p),
          "valid_votes":sum(x.status=="valid" for x in v),"deducted_votes":sum(x.status=="deducted" for x in v),
          "restored_votes":sum(bool(x.data.get("restored")) for x in v),
          "manual_votes":sum(not x.data.get("undone") for x in m)}
    async def owner_overview(self):
        g=await self.records.list("GIVEAWAY"); p=await self.records.list("PREMIUM_PAYMENT"); a=await self.records.list("PREMIUM_ACCOUNT")
        return {"total_giveaways":len(g),"active_giveaways":sum(x.data.get("state")=="ACTIVE" for x in g),
                "pending_payments":sum(x.status=="pending" for x in p),"approved_payments":sum(x.status=="approved" for x in p),
                "premium_accounts":sum(x.data.get("expires_at",0)>time.time() for x in a)}
    async def global_analytics(self,days=30):
        since=time.time()-max(1,min(int(days),365))*86400
        g=[x for x in await self.records.list("GIVEAWAY") if x.created_at>=since]
        p=[x for x in await self.records.list("PARTICIPANT") if x.created_at>=since]
        v=[x for x in await self.records.list("VOTE") if x.created_at>=since]
        rows={x.id:{"title":x.data.get("title","Untitled"),"state":x.data.get("state"),"participants":0,"valid_votes":0} for x in g}
        for x in p:
            if x.data.get("giveaway_id") in rows: rows[x.data["giveaway_id"]]["participants"]+=1
        for x in v:
            if x.status=="valid" and x.data.get("giveaway_id") in rows: rows[x.data["giveaway_id"]]["valid_votes"]+=1
        return {"days":max(1,min(int(days),365)),"giveaways":len(g),
          "active_giveaways":sum(x.data.get("state")=="ACTIVE" for x in g),"ended_giveaways":sum(x.data.get("state")=="ENDED" for x in g),
          "participants":len(p),"approved_participants":sum(x.status=="approved" for x in p),
          "pending_participants":sum(x.status=="pending_review" for x in p),"rejected_participants":sum(x.status=="rejected" for x in p),
          "valid_votes":sum(x.status=="valid" for x in v),"deducted_votes":sum(x.status=="deducted" for x in v),
          "manual_votes":len(await self.records.list("MANUAL_VOTE")),"top_giveaways":sorted(rows.values(),key=lambda x:x["valid_votes"],reverse=True)[:5]}

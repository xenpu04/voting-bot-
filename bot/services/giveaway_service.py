"""Giveaway lifecycle and host authorization."""
from __future__ import annotations
import time
class GiveawayService:
    def __init__(self,records,audit): self.records=records; self.audit=audit
    async def create_giveaway(self,host_id,channel_id,config):
        end=float(config.get("end_time") or 0)
        if end<=time.time(): raise ValueError("Giveaway end time must be in the future")
        data={
            "host_id":int(host_id),"channel_id":int(channel_id),
            "title":str(config["title"]).strip(),"description":str(config.get("description","")),
            "prize":str(config.get("prize","")),"start_time":time.time(),"end_time":end,
            "min_votes":int(config.get("min_votes",0)),"max_winners":int(config.get("max_winners",1)),
            "required_channels":config.get("required_channels") or [],
            "review_chat_id":config.get("review_chat_id"),
            "multi_vote_enabled":bool(config.get("multi_vote_enabled",True)),
            "winner_rule":config.get("winner_rule","highest"),"tie_rule":config.get("tie_rule","all"),
            "state":"ACTIVE",
        }
        if not data["title"] or len(data["title"])>80: raise ValueError("Invalid giveaway title")
        rec=await self.records.save("GIVEAWAY",data,status="ACTIVE")
        await self.audit.log("giveaway_created",host_id,rec.id,{"title":data["title"]})
        return rec
    async def get(self,giveaway_id): return await self.records.get(giveaway_id)
    async def is_host(self,giveaway_id,user_id):
        rec=await self.get(giveaway_id); return bool(rec and rec.data.get("host_id")==int(user_id))
    async def list_active(self):
        rows=await self.records.find("GIVEAWAY",state="ACTIVE")
        return [r for r in rows if r.status=="ACTIVE"]
    async def list_by_host(self,host_id): return await self.records.find("GIVEAWAY",host_id=int(host_id))
    async def update_config(self,giveaway_id,actor_id,**fields):
        rec=await self.get(giveaway_id)
        if rec is None or rec.data.get("state")!="ACTIVE": return None
        if "multi_vote_enabled" in fields and bool(fields["multi_vote_enabled"])!=bool(rec.data.get("multi_vote_enabled")):
            raise ValueError("Voting mode is locked after publication")
        updated=await self.records.update(giveaway_id,data=fields)
        await self.audit.log("giveaway_updated",actor_id,giveaway_id,{"fields":list(fields)})
        return updated
    async def end_giveaway(self,giveaway_id,actor_id,reason):
        rec=await self.records.try_transition(giveaway_id,"ACTIVE","ENDED",data={"state":"ENDED","ended_at":time.time(),"ended_reason":reason})
        if rec: await self.audit.log("giveaway_ended",actor_id,giveaway_id,{"reason":reason})
        return rec

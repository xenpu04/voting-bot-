"""Minimum-vote winner selection with explicit tie policies."""
from __future__ import annotations
import random
class WinnerService:
    def __init__(self,records,audit): self.records=records; self.audit=audit
    async def select_winners(self,giveaway_id,actor_id):
        g=await self.records.get(giveaway_id)
        if not g:return []
        rows=await self.records.find("PARTICIPANT",giveaway_id=giveaway_id)
        eligible=[x for x in rows if x.status=="approved" and not x.data.get("disqualified") and x.data.get("votes",0)>=g.data.get("min_votes",0)]
        if not eligible:return []
        eligible.sort(key=lambda x:x.data.get("votes",0),reverse=True)
        max_winners=max(1,int(g.data.get("max_winners",1))); top=eligible[0].data.get("votes",0)
        tied=[x for x in eligible if x.data.get("votes",0)==top]
        rule=g.data.get("tie_rule","all")
        if len(tied)>max_winners and rule=="host": return {"needs_host_selection":True,"candidates":tied}
        if len(tied)>max_winners and rule=="random": winners=random.sample(tied,max_winners)
        elif len(tied)>max_winners and rule=="all": winners=tied
        else:winners=eligible[:max_winners]
        for p in winners: await self.audit.log("winner_selected",actor_id,giveaway_id,{"participant_id":p.id,"votes":p.data.get("votes",0)})
        return winners

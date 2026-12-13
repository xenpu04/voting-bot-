"""Campaign-scoped voting with atomic uniqueness and host vote adjustments."""
from __future__ import annotations
class VoteError(Exception): pass
class VoteService:
    def __init__(self,records,audit): self.records=records; self.audit=audit
    async def multi_vote_enabled(self,giveaway_id):
        campaign=await self.records.get(giveaway_id)
        return bool(campaign and campaign.data.get("multi_vote_enabled",True))
    async def _participant(self,giveaway_id,participant_id):
        p=await self.records.get(participant_id)
        return p if p and p.type=="PARTICIPANT" and p.data.get("giveaway_id")==giveaway_id else None
    async def cast_vote(self,giveaway_id,participant_id,voter_id,voter_name="",voter_username=""):
        campaign=await self.records.get(giveaway_id)
        if campaign is None or campaign.data.get("state")!="ACTIVE": raise VoteError("giveaway_ended")
        p=await self._participant(giveaway_id,participant_id)
        if p is None: raise VoteError("invalid_participant")
        if p.status!="approved": raise VoteError("not_approved")
        if p.data.get("disqualified"): raise VoteError("disqualified")
        if int(p.data.get("telegram_id",0))==int(voter_id): raise VoteError("self_vote")
        unique={"giveaway_id":giveaway_id,"voter_id":int(voter_id)}
        if campaign.data.get("multi_vote_enabled",True): unique["participant_id"]=participant_id
        vote,created=await self.records.save_if_unique(
            "VOTE",unique,{"giveaway_id":giveaway_id,"participant_id":participant_id,
            "voter_id":int(voter_id),"voter_name":voter_name,"voter_username":voter_username},status="valid")
        if not created: raise VoteError("already_voted")
        await self._increment(participant_id,1)
        await self.audit.log("vote_cast",voter_id,giveaway_id,{"participant_id":participant_id,"vote_id":vote.id})
        return vote
    async def _increment(self,participant_id,delta):
        rec=await self.records.get(participant_id)
        if rec: await self.records.update(participant_id,data={"votes":max(0,int(rec.data.get("votes",0))+int(delta))})
    async def add_manual_vote(self,giveaway_id,participant_id,host_id,amount):
        if amount<=0 or await self._participant(giveaway_id,participant_id) is None: raise VoteError("invalid_participant")
        action=await self.records.save("MANUAL_VOTE",{"giveaway_id":giveaway_id,"participant_id":participant_id,"host_id":host_id,"amount":amount,"direction":"ADD"},status="valid")
        await self._increment(participant_id,amount); await self.audit.log("manual_vote_add",host_id,giveaway_id,{"participant_id":participant_id,"amount":amount})
        return action
    async def remove_manual_vote(self,giveaway_id,participant_id,host_id,amount):
        if amount<=0 or await self._participant(giveaway_id,participant_id) is None: raise VoteError("invalid_participant")
        action=await self.records.save("MANUAL_VOTE",{"giveaway_id":giveaway_id,"participant_id":participant_id,"host_id":host_id,"amount":amount,"direction":"REMOVE"},status="valid")
        await self._increment(participant_id,-amount); await self.audit.log("manual_vote_remove",host_id,giveaway_id,{"participant_id":participant_id,"amount":amount})
        return action
    async def undo_last_manual_action(self,giveaway_id,host_id):
        rows=await self.records.find("MANUAL_VOTE",giveaway_id=giveaway_id,host_id=host_id)
        rows=[r for r in rows if not r.data.get("undone")]
        if not rows: raise VoteError("nothing_to_undo")
        last=rows[-1]; delta=-int(last.data["amount"]) if last.data["direction"]=="ADD" else int(last.data["amount"])
        await self._increment(last.data["participant_id"],delta)
        await self.records.update(last.id,data={"undone":True})
        return last,last.data["participant_id"]
    async def deduct_for_membership_leave(self,giveaway_id,voter_id,participant_id):
        row=await self.records.find_one("VOTE",giveaway_id=giveaway_id,voter_id=voter_id,participant_id=participant_id)
        if not row or row.status!="valid": return None
        updated=await self.records.update(row.id,status="deducted",data={"deduction_reason":"left_required_channel"})
        await self._increment(participant_id,-1); return updated
    async def restore_after_membership_rejoin(self,giveaway_id,voter_id,participant_id):
        row=await self.records.find_one("VOTE",giveaway_id=giveaway_id,voter_id=voter_id,participant_id=participant_id)
        if not row or row.status!="deducted": return None
        updated=await self.records.update(row.id,status="valid",data={"restored":True})
        await self._increment(participant_id,1); return updated

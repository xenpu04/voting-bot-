"""Participant registration, moderation state and review decisions."""
from __future__ import annotations
import time
from services.moderation_pipeline import ModerationOutcome

class ParticipantService:
    ACTIVE={"approved","pending_review"}
    def __init__(self,records,audit,moderation):
        self.records=records;self.audit=audit;self.moderation=moderation
    async def get_active_entry(self,giveaway_id,telegram_id):
        rows=await self.records.find("PARTICIPANT",giveaway_id=giveaway_id,telegram_id=int(telegram_id))
        return next((r for r in reversed(rows) if r.status in self.ACTIVE),None)
    async def latest_entry(self,giveaway_id,telegram_id):
        rows=await self.records.find("PARTICIPANT",giveaway_id=giveaway_id,telegram_id=int(telegram_id))
        return rows[-1] if rows else None
    async def already_registered(self,giveaway_id,telegram_id):
        return await self.get_active_entry(giveaway_id,telegram_id) is not None
    async def register(self,giveaway_id,telegram_id,name):
        existing=await self.get_active_entry(giveaway_id,telegram_id)
        if existing:return existing,"already_registered"
        if self.moderation.name_filter.contains_link_or_contact(name):
            outcome,reason=ModerationOutcome.REJECT,"Links/contact details are not allowed"
        elif self.moderation.name_filter.is_blocked(name):
            outcome,reason=ModerationOutcome.REJECT,"Blocked by local filter"
        else:
            outcome,reason=await self.moderation.evaluate(name)
        status={ModerationOutcome.APPROVE:"approved",ModerationOutcome.REJECT:"rejected",
                ModerationOutcome.SEVERE_REJECT:"rejected",ModerationOutcome.MANUAL_REVIEW:"pending_review"}[outcome]
        old=await self.records.find("PARTICIPANT",giveaway_id=giveaway_id,telegram_id=int(telegram_id))
        attempt=max([int(x.data.get("attempt",1)) for x in old] or [0])+1
        data={"giveaway_id":giveaway_id,"telegram_id":int(telegram_id),"name":name,"votes":0,
              "attempt":attempt,"moderation_reason":reason,
              "severe_moderation":outcome==ModerationOutcome.SEVERE_REJECT,
              "submitted_at":time.time()}
        rec,created=await self.records.save_if_unique(
            "PARTICIPANT",{"giveaway_id":giveaway_id,"telegram_id":int(telegram_id),"attempt":attempt},
            data,status=status)
        if not created:
            return rec,("already_registered" if rec.status in self.ACTIVE else rec.status)
        await self.audit.log("participant_"+status,telegram_id,giveaway_id,{"participant_id":rec.id,"reason":reason})
        return rec,status
    async def decide_review(self,participant_id,reviewer_id,decision,reason=""):
        if decision not in {"approved","rejected"}:raise ValueError("Invalid decision")
        rec=await self.records.get(participant_id)
        if rec is None or rec.status!="pending_review":return None
        updated=await self.records.try_transition(participant_id,"pending_review",decision,data={
            "review_decision_locked":True,"reviewed_by":int(reviewer_id),"reviewed_at":time.time(),"reject_reason":reason})
        if updated:await self.audit.log("participant_manual_"+("approve" if decision=="approved" else "reject"),reviewer_id,updated.data.get("giveaway_id"),{"participant_id":participant_id})
        return updated
    async def approve(self,participant_id,reviewer_id):return await self.decide_review(participant_id,reviewer_id,"approved")
    async def reject(self,participant_id,reviewer_id,reason=""):return await self.decide_review(participant_id,reviewer_id,"rejected",reason)
    async def list_for_giveaway(self,giveaway_id,status=None):
        rows=await self.records.find("PARTICIPANT",giveaway_id=giveaway_id)
        return [r for r in rows if status is None or r.status==status]
    async def disqualify(self,participant_id,host_id):
        rec=await self.records.update(participant_id,data={"disqualified":True})
        if rec:await self.audit.log("participant_disqualified",host_id,rec.data.get("giveaway_id"),{"participant_id":participant_id})
        return rec
    async def undisqualify(self,participant_id,host_id):
        rec=await self.records.update(participant_id,data={"disqualified":False})
        if rec:await self.audit.log("participant_undisqualified",host_id,rec.data.get("giveaway_id"),{"participant_id":participant_id})
        return rec

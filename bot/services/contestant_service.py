"""Publish approved contestant posts once and refresh their vote cards."""
from __future__ import annotations
import logging
from telegram.error import TelegramError
from utils.formatting import participant_card
from utils.keyboards import vote_button,disqualified_vote_button
logger=logging.getLogger("contestant_service")
class ContestantService:
    def __init__(self,records,giveaway_service,participant_service):
        self.records=records;self.giveaway_service=giveaway_service;self.participant_service=participant_service
    async def publish_if_needed(self,bot,giveaway_id,participant_id):
        participant=await self.records.get(participant_id)
        giveaway=await self.giveaway_service.get(giveaway_id)
        if not participant or participant.type!="PARTICIPANT" or participant.status!="approved" or not giveaway:return False
        claim,created=await self.records.save_if_unique("CONTESTANT_PUBLISH",{"participant_id":participant_id},
            {"participant_id":participant_id,"giveaway_id":giveaway_id},status="pending")
        if not created:return claim.status=="done"
        try:
            msg=await bot.send_message(chat_id=giveaway.data["channel_id"],
                text=participant_card(participant.data.get("name",""),participant.data.get("telegram_id"),participant.data.get("votes",0)),
                parse_mode="HTML",
                reply_markup=vote_button(giveaway_id,participant_id,participant.data.get("votes",0),getattr(bot,"username",None)))
        except TelegramError as exc:
            await self.records.update(claim.id,status="failed",data={"error":type(exc).__name__})
            logger.warning("Contestant publication failed (%s)",type(exc).__name__)
            return False
        await self.records.update(claim.id,status="done",data={"message_id":msg.message_id})
        await self.records.update(participant_id,data={"published":True,"channel_id":giveaway.data["channel_id"],"message_id":msg.message_id})
        return True
    async def publish_all_pending(self,bot,giveaway_id):
        count=0
        for p in await self.participant_service.list_for_giveaway(giveaway_id,status="approved"):
            if await self.publish_if_needed(bot,giveaway_id,p.id):count+=1
        return count
    async def refresh_card(self,bot,participant_id):
        p=await self.records.get(participant_id)
        if not p or not p.data.get("channel_id") or not p.data.get("message_id"):return False
        try:
            await bot.edit_message_reply_markup(chat_id=p.data["channel_id"],message_id=p.data["message_id"],
                reply_markup=vote_button(p.data.get("giveaway_id"),p.id,p.data.get("votes",0),getattr(bot,"username",None)))
            return True
        except TelegramError:return False
    async def remove_published_entry(self,bot,participant_id):
        p=await self.records.get(participant_id)
        if not p:return False
        try:
            if p.data.get("channel_id") and p.data.get("message_id"):
                await bot.delete_message(chat_id=p.data["channel_id"],message_id=p.data["message_id"])
        except TelegramError:pass
        await self.records.update(participant_id,data={"published":False})
        return True
    async def _set_disqualified_card(self,bot,participant_id,disqualified):
        p=await self.records.get(participant_id)
        if not p or not p.data.get("channel_id") or not p.data.get("message_id"):return False
        markup=disqualified_vote_button(p.data.get("giveaway_id"),p.id) if disqualified else vote_button(p.data.get("giveaway_id"),p.id,p.data.get("votes",0),getattr(bot,"username",None))
        text=participant_card(p.data.get("name",""),p.data.get("telegram_id"),p.data.get("votes",0),disqualified)
        try:
            await bot.edit_message_text(chat_id=p.data["channel_id"],message_id=p.data["message_id"],text=text,parse_mode="HTML",reply_markup=markup)
            return True
        except TelegramError:return False
    async def mark_disqualified(self,bot,participant_id):return await self._set_disqualified_card(bot,participant_id,True)
    async def mark_requalified(self,bot,participant_id):return await self._set_disqualified_card(bot,participant_id,False)

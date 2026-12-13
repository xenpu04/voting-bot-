"""Numeric Telegram-ID authorization for Owner, Bot Admin and Payment Admin."""
from __future__ import annotations
from config import CONFIG
from telegram.error import TelegramError
class Permissions:
    def __init__(self,bot,records,payment_admin_ids=None,bot_admin_ids=None):
        self.bot=bot; self.records=records
        self.payment_admin_ids=set(payment_admin_ids or {CONFIG.owner_id})
        self.bot_admin_ids=set(bot_admin_ids or CONFIG.bot_admin_ids)
    def is_owner(self,user_id): return int(user_id)==CONFIG.owner_id
    def is_bot_admin(self,user_id): return self.is_owner(user_id) or int(user_id) in self.bot_admin_ids
    def is_payment_admin(self,user_id): return self.is_owner(user_id) or int(user_id) in self.payment_admin_ids
    def grant_bot_admin(self,user_id): self.bot_admin_ids.add(int(user_id))
    def revoke_bot_admin(self,user_id): self.bot_admin_ids.discard(int(user_id))
    def grant_payment_admin(self,user_id): self.payment_admin_ids.add(int(user_id))
    def revoke_payment_admin(self,user_id): self.payment_admin_ids.discard(int(user_id))
    async def is_giveaway_host(self,giveaway_id,user_id):
        g=await self.records.get(giveaway_id); return bool(g and int(g.data.get("host_id",0))==int(user_id))
    async def is_channel_admin(self,channel_id,user_id):
        try:
            member=await self.bot.get_chat_member(channel_id,user_id)
            return member.status in {"creator","administrator"}
        except TelegramError: return False
    async def is_channel_owner(self,channel_record_id,user_id):
        rec=await self.records.get(channel_record_id)
        return bool(rec and rec.type=="CHANNEL" and rec.status=="active" and (rec.data.get("owner_id")==int(user_id) or int(user_id) in (rec.data.get("admin_ids") or [])))
    async def is_review_admin(self,giveaway_id,user_id):
        rec=await self.records.get(giveaway_id)
        if not rec: return False
        chat=rec.data.get("review_chat_id")
        if not chat: return False
        if int(chat)>0: return int(chat)==int(user_id)
        return await self.is_channel_admin(int(chat),int(user_id))
    async def persist_payment_admin_grant(self,user_id):
        rec=await self.records.find_one("PAYMENT_ADMIN_GRANT",user_id=int(user_id))
        if rec: await self.records.update(rec.id,status="active")
        else: await self.records.save("PAYMENT_ADMIN_GRANT",{"user_id":int(user_id)},status="active")
    async def persist_payment_admin_revoke(self,user_id):
        rec=await self.records.find_one("PAYMENT_ADMIN_GRANT",user_id=int(user_id))
        if rec: await self.records.update(rec.id,status="revoked")
    async def load_payment_admins(self):
        for rec in await self.records.list("PAYMENT_ADMIN_GRANT",status="active"): self.payment_admin_ids.add(int(rec.data["user_id"]))
    async def persist_bot_admin_grant(self,user_id):
        rec=await self.records.find_one("BOT_ADMIN_GRANT",user_id=int(user_id))
        if rec: await self.records.update(rec.id,status="active")
        else: await self.records.save("BOT_ADMIN_GRANT",{"user_id":int(user_id)},status="active")
    async def persist_bot_admin_revoke(self,user_id):
        rec=await self.records.find_one("BOT_ADMIN_GRANT",user_id=int(user_id))
        if rec: await self.records.update(rec.id,status="revoked")
    async def load_bot_admins(self):
        for rec in await self.records.list("BOT_ADMIN_GRANT",status="active"): self.bot_admin_ids.add(int(rec.data["user_id"]))

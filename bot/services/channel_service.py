"""Public/private channel connection with live requester and bot permission checks."""
from __future__ import annotations
import time
from telegram.error import TelegramError
class ChannelError(Exception):
    def __init__(self,code,detail=""): self.code=code;self.detail=detail;super().__init__(code)
def normalize_channel_ref(value):
    value=(value or "").strip()
    for prefix in ("https://t.me/","http://t.me/"): value=value.removeprefix(prefix)
    value=value.split("?",1)[0].strip("/")
    if value.lstrip("-").isdigit(): return value
    return value if value.startswith("@") else "@"+value
class ChannelService:
    def __init__(self,bot,records,audit):self.bot=bot;self.records=records;self.audit=audit
    async def _member(self,chat_id,user_id):
        try:return await self.bot.get_chat_member(chat_id=chat_id,user_id=user_id)
        except TelegramError:return None
    async def add_channel(self,owner_id,raw_ref):
        ref=normalize_channel_ref(raw_ref)
        if not ref:raise ChannelError("invalid_input")
        target=int(ref) if ref.lstrip("-").isdigit() else ref
        try:chat=await self.bot.get_chat(target)
        except TelegramError as exc:raise ChannelError("not_found",type(exc).__name__)
        if chat.type!="channel":raise ChannelError("not_a_channel")
        requester=await self._member(chat.id,owner_id)
        if requester is None or requester.status not in {"creator","administrator"}:raise ChannelError("requester_not_admin")
        bot_member=await self._member(chat.id,self.bot.id)
        if bot_member is None:raise ChannelError("bot_absent")
        if bot_member.status not in {"creator","administrator"}:raise ChannelError("bot_not_admin")
        missing=[]
        if bot_member.status=="administrator":
            for attr in ("can_post_messages","can_edit_messages"):
                if getattr(bot_member,attr,False) is not True:missing.append(attr)
        if missing:raise ChannelError("missing_permissions",",".join(missing))
        rec,created=await self.records.save_if_unique("CHANNEL",{"chat_id":chat.id},
            {"owner_id":int(owner_id),"admin_ids":[],"chat_id":chat.id,"title":chat.title or chat.username or str(chat.id),
             "username":chat.username,"verified":True,"last_verified_at":time.time()},status="active")
        if not created:
            admins=list(rec.data.get("admin_ids") or [])
            if rec.data.get("owner_id")!=int(owner_id) and owner_id not in admins:
                admins.append(int(owner_id)); rec=await self.records.update(rec.id,data={"admin_ids":admins}) or rec
            elif rec.data.get("owner_id")==int(owner_id):raise ChannelError("already_connected_self")
        await self.audit.log("channel_connected",owner_id,details={"chat_id":chat.id,"channel_record_id":rec.id})
        return rec
    async def list_for_owner(self,owner_id):
        rows=await self.records.list("CHANNEL",status="active")
        out=[]
        for rec in rows:
            if rec.data.get("owner_id")==int(owner_id) or int(owner_id) in (rec.data.get("admin_ids") or []):
                if rec.data.get("owner_id")!=int(owner_id):
                    member=await self._member(rec.data["chat_id"],owner_id)
                    if member is None or member.status not in {"creator","administrator"}:continue
                out.append(rec)
        return out
    async def get(self,record_id):
        rec=await self.records.get(record_id)
        return rec if rec and rec.type=="CHANNEL" and rec.status=="active" else None
    async def get_owned(self,record_id,owner_id):
        rec=await self.get(record_id)
        if not rec:return None
        if rec.data.get("owner_id")==int(owner_id):return rec
        if int(owner_id) not in (rec.data.get("admin_ids") or []):return None
        member=await self._member(rec.data["chat_id"],owner_id)
        return rec if member and member.status in {"creator","administrator"} else None
    async def set_active_channel(self,owner_id,record_id):
        rec=await self.get_owned(record_id,owner_id)
        if not rec:raise ChannelError("not_found")
        bot_member=await self._member(rec.data["chat_id"],self.bot.id)
        if not bot_member or bot_member.status not in {"creator","administrator"}:raise ChannelError("bot_not_admin")
        user=await self.records.find_one("USER",user_id=int(owner_id))
        if user:await self.records.update(user.id,data={"active_channel_id":record_id})
        else:await self.records.save("USER",{"user_id":int(owner_id),"active_channel_id":record_id})
        return rec
    async def get_active_channel(self,owner_id):
        user=await self.records.find_one("USER",user_id=int(owner_id))
        return await self.get_owned(user.data.get("active_channel_id"),owner_id) if user and user.data.get("active_channel_id") else None
    async def remove_channel(self,owner_id,record_id):
        rec=await self.get_owned(record_id,owner_id)
        if not rec:raise ChannelError("not_found")
        if rec.data.get("owner_id")==int(owner_id):updated=await self.records.update(rec.id,status="removed")
        else:
            admins=[x for x in rec.data.get("admin_ids",[]) if x!=int(owner_id)]
            updated=await self.records.update(rec.id,data={"admin_ids":admins})
        await self.audit.log("channel_removed",owner_id,details={"channel_record_id":record_id})
        return updated or rec

"""Tri-state Telegram membership verification: member / not_member / unknown."""
from __future__ import annotations
import asyncio
from telegram import Bot
from telegram.error import TelegramError
ACTIVE_STATUSES={"member","administrator","creator"}
class MembershipService:
    def __init__(self,bot:Bot):
        self.bot=bot
        self._semaphore=asyncio.Semaphore(12)
        self._cache={}
    async def check_member(self,user_id:int,channel_id:int|str)->bool|None:
        key=(int(user_id),str(channel_id))
        cached=self._cache.get(key)
        import time
        if cached and cached[1]>time.monotonic(): return cached[0]
        try:
            async with self._semaphore:
                member=await asyncio.wait_for(self.bot.get_chat_member(chat_id=channel_id,user_id=user_id),timeout=8)
            result=member.status in ACTIVE_STATUSES
            self._cache[key]=(result,time.monotonic()+15 if result else time.monotonic()+3)
            return result
        except (TelegramError,asyncio.TimeoutError):
            return None
    async def check_membership_of_all(self,user_id:int,channel_ids:list[int|str])->tuple[str,list[int|str]]:
        if not channel_ids: return "member",[]
        values=await asyncio.gather(*(self.check_member(user_id,x) for x in channel_ids))
        unknown=[cid for cid,result in zip(channel_ids,values) if result is None]
        missing=[cid for cid,result in zip(channel_ids,values) if result is False]
        if unknown: return "unknown",unknown
        if missing: return "not_member",missing
        return "member",[]
    async def is_member_of_all(self,user_id:int,channel_ids:list[int|str])->tuple[bool,list[int|str]]:
        status,details=await self.check_membership_of_all(user_id,channel_ids)
        return status=="member",details
    async def is_member(self,user_id:int,channel_id:int|str)->bool:
        return await self.check_member(user_id,channel_id) is True

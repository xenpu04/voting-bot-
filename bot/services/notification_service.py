"""User notifications with safe handling of Telegram delivery failures."""
from __future__ import annotations
import logging
from telegram.error import TelegramError
from utils.formatting import esc,fmt_time
logger=logging.getLogger("notifications")
class NotificationService:
    def __init__(self,bot):self.bot=bot
    async def send(self,chat_id,text,reply_markup=None):
        try:return await self.bot.send_message(chat_id=chat_id,text=text,parse_mode="HTML",reply_markup=reply_markup)
        except TelegramError as exc:logger.info("Notification delivery failed (%s)",type(exc).__name__)
    async def participant_approved(self,user_id,title):await self.send(user_id,f"✅ Your entry for <b>{esc(title)}</b> was approved.")
    async def participant_rejected(self,user_id,title,reason=""):await self.send(user_id,f"❌ Your entry for <b>{esc(title)}</b> was not approved. You may try another name.")
    async def premium_activated(self,user_id,plan,expires):await self.send(user_id,f"💎 Premium activated: <b>{esc(plan)}</b>\nExpires: {fmt_time(expires)}")
    async def premium_renewed(self,user_id,plan,old,new):await self.send(user_id,f"💎 Premium renewed: <b>{esc(plan)}</b>\nNew expiry: {fmt_time(new)}")
    async def payment_rejected(self,user_id,reason):await self.send(user_id,f"Payment was not approved: {esc(reason)}")
    async def premium_expiry_warning(self,user_id,days,expires):await self.send(user_id,f"⚠️ Premium expires in {days} day(s), on {fmt_time(expires)}.")
    async def premium_expired(self,user_id):await self.send(user_id,"Your Premium access has expired. Your history is unchanged.")

"""
services/membership_service.py
Checks required-channel membership before voting, and via background
polling afterward (spec section 28). Uses Bot.get_chat_member, the
legitimate Bot API method for this — bots CANNOT be notified in real time
of arbitrary users leaving a channel, so ongoing monitoring is done by
periodic polling in a background task (see services/background_tasks.py),
not a push webhook (Telegram doesn't offer one for this).
"""
from __future__ import annotations
import asyncio
from telegram import Bot
from telegram.error import TelegramError

ACTIVE_STATUSES = {"member", "administrator", "creator"}


def chat_member_is_active(member) -> bool:
    """Treat restricted users as members only when Telegram says is_member=True."""
    status = str(getattr(getattr(member, "status", "unknown"), "value", getattr(member, "status", "unknown"))).lower().split(".")[-1]
    if status in ACTIVE_STATUSES:
        return True
    return status == "restricted" and bool(getattr(member, "is_member", False))


def get_vote_required_channels(giveaway, global_channel=None) -> list[int | str]:
    """Every normal vote requires the global gate, campaign gates and the
    actual channel in which this giveaway's voting cards are published."""
    channels: list[int | str] = []
    candidates = []
    if global_channel not in (None, ""):
        candidates.append(global_channel)
    candidates.extend(giveaway.data.get("required_channels") or [])
    voting_channel = giveaway.data.get("channel_id")
    if voting_channel not in (None, ""):
        candidates.append(voting_channel)
    seen: set[str] = set()
    for channel in candidates:
        key = str(channel).strip()
        if key and key not in seen:
            seen.add(key)
            channels.append(channel)
    return channels


class MembershipService:
    def __init__(self, bot: Bot):
        self.bot = bot

    async def check_membership_of_all(self, user_id: int, channel_ids: list[int | str]) -> tuple[str, list[int | str]]:
        """Return member, not_member, or unknown without conflating Telegram API errors."""
        if not channel_ids:
            return "member", []
        results = await asyncio.gather(*(self.check_member(user_id, cid) for cid in channel_ids))
        missing = [cid for cid, status in zip(channel_ids, results) if status is False]
        unknown = [cid for cid, status in zip(channel_ids, results) if status is None]
        if unknown:
            return "unknown", unknown
        if missing:
            return "not_member", missing
        return "member", []

    async def is_member_of_all(self, user_id: int, channel_ids: list[int | str]) -> tuple[bool, list[int | str]]:
        status, details = await self.check_membership_of_all(user_id, channel_ids)
        return status == "member", details

    async def check_member(self, user_id: int, channel_id: int | str) -> bool | None:
        try:
            member = await self.bot.get_chat_member(chat_id=channel_id, user_id=user_id)
            return chat_member_is_active(member)
        except TelegramError:
            return None

    async def is_member(self, user_id: int, channel_id: int | str) -> bool:
        # Legacy callers still receive fail-closed boolean semantics.
        return await self.check_member(user_id, channel_id) is True

"""
services/giveaway_host_channel_service.py

Giveaway destination channels are stored separately from CHANNEL records.
CHANNEL records are the existing Premium Force Join configuration; this
service owns only the channel where a giveaway is hosted/published.
"""
from __future__ import annotations

import time

from telegram.error import TelegramError

from services.channel_service import (
    ChannelError,
    ChannelService,
    _is_linked,
    _normalize_channel_ref,
)


class GiveawayHostChannelService(ChannelService):
    """Per-host giveaway destinations, isolated from Force Join channels.

    The live leaderboard is moved to the bottom after a new approved entry.
    That requires permission to delete the previous bot-authored board;
    Force Join channels do not need this permission.
    """

    RECORD_TYPE = "GIVEAWAY_HOST_CHANNEL"
    required_bot_permissions = (
        *ChannelService.required_bot_permissions,
        "can_delete_messages",
    )

    async def add_channel(self, owner_id: int, raw_ref: str):
        ref = _normalize_channel_ref(raw_ref)
        if not ref:
            raise ChannelError("invalid_input", "Empty channel reference.")

        chat_id_arg = int(ref) if ref.lstrip("-").isdigit() else ref
        try:
            chat = await self.bot.get_chat(chat_id=chat_id_arg)
        except TelegramError as exc:
            raise ChannelError("not_found", str(exc)) from exc

        if chat.type != "channel":
            raise ChannelError("not_a_channel", f"'{chat.type}' is not a channel.")

        # Both sides must be administrators at connect time.
        if not await self._requester_is_channel_admin(chat.id, owner_id):
            raise ChannelError("requester_not_admin")

        verification = await self._verify_live(chat.id)
        if not verification.bot_present:
            raise ChannelError("bot_absent")
        if not verification.bot_is_admin:
            raise ChannelError("bot_not_admin")
        if verification.missing_permissions:
            raise ChannelError("missing_permissions", ",".join(verification.missing_permissions))

        rec, created = await self.records.save_if_unique(
            self.RECORD_TYPE,
            unique_fields={"chat_id": chat.id},
            data={
                "owner_id": owner_id,
                "chat_id": chat.id,
                "title": chat.title or chat.username or str(chat.id),
                "username": chat.username,
                "verified": True,
                "last_verified_at": time.time(),
            },
            status="active",
        )
        if not created:
            if rec.status != "active":
                # A deliberately disconnected channel may be claimed again.
                # Reactivation clears stale delegated-admin links.
                rec = await self.records.update(
                    rec.id,
                    data={
                        "owner_id": int(owner_id),
                        "admin_ids": [],
                        "title": chat.title or chat.username or str(chat.id),
                        "username": chat.username,
                        "verified": True,
                        "last_verified_at": time.time(),
                    },
                    status="active",
                ) or rec
            elif int(rec.data.get("owner_id") or 0) == int(owner_id):
                raise ChannelError("already_connected_self")
            else:
                # A Telegram administrator is not automatically the owner of
                # this Bot-side hosting destination. Do not share ownership:
                # separate hosts need separate channel records and campaigns.
                raise ChannelError("already_connected_other")

        await self.audit.log(
            "giveaway_host_channel_connected",
            owner_id,
            details={"channel_record_id": rec.id, "chat_id": chat.id},
        )
        return rec

    async def list_for_owner(self, owner_id: int):
        channels = await self.records.list(self.RECORD_TYPE, status="active")
        # Hosting destinations are private to their primary Bot-side owner.
        # Historical admin_ids on shared records are deliberately not treated
        # as ownership, otherwise two hosts can publish into one campaign feed.
        linked = [
            c for c in channels
            if int(c.data.get("owner_id") or 0) == int(owner_id)
        ]
        # Always check the real Telegram admin status, including for the
        # primary owner, so a demoted host cannot pick a stale channel.
        result = []
        for channel in linked:
            if await self._requester_is_channel_admin(channel.data["chat_id"], owner_id):
                result.append(channel)
        return result

    async def get(self, channel_record_id: str):
        rec = await self.records.get(channel_record_id)
        if rec is None or rec.type != self.RECORD_TYPE or rec.status != "active":
            return None
        return rec

    async def get_owned(self, channel_record_id: str, owner_id: int):
        rec = await self.get(channel_record_id)
        if rec is None or int(rec.data.get("owner_id") or 0) != int(owner_id):
            return None
        if not await self._requester_is_channel_admin(rec.data["chat_id"], owner_id):
            return None
        return rec

    async def verify_for_host(self, channel_record_id: str, owner_id: int):
        """Re-check the host and bot's admin rights immediately before use."""
        rec = await self.get_owned(channel_record_id, owner_id)
        if rec is None:
            raise ChannelError("requester_not_admin")

        verification = await self._verify_live(rec.data["chat_id"])
        if not verification.bot_present:
            raise ChannelError("bot_absent")
        if not verification.bot_is_admin:
            raise ChannelError("bot_not_admin")
        if verification.missing_permissions:
            raise ChannelError("missing_permissions", ",".join(verification.missing_permissions))

        updated = await self.records.update(
            channel_record_id,
            data={
                "verified": True,
                "last_verified_at": time.time(),
                "last_missing_permissions": [],
            },
        )
        return updated or rec

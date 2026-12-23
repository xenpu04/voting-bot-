"""Telegram-private welcome delivery for Force-Join membership events.

For ordinary group joins this uses Telegram Bot API ephemeral messages: they
appear privately to the joining member inside the group timeline and are not
visible to other members. For join-request invite links, Telegram grants the
bot a temporary private-chat ID that can receive a real DM for five minutes.
"""
from __future__ import annotations

import logging
import time
from types import SimpleNamespace

from telegram.error import Forbidden, TelegramError

from utils.formatting import esc

logger = logging.getLogger("join_welcome")


def _value(raw) -> str:
    return str(getattr(raw, "value", raw) or "").lower().split(".")[-1]


def _normalize_ref(raw) -> str:
    value = str(raw or "").strip()
    if value.startswith("https://t.me/"):
        value = value.rsplit("/", 1)[-1]
    return value.casefold()


def _member_right(member, field: str) -> bool:
    value = getattr(member, field, None)
    if value is None:
        value = (getattr(member, "api_kwargs", None) or {}).get(field, False)
    return bool(value)


class JoinWelcomeError(ValueError):
    """Safe, user-displayable validation failure for welcome target setup."""


class JoinWelcomeService:
    """Send one private welcome per genuine join event, deduplicated by update_id."""

    SETTING_KEY = "join_welcome_dm_enabled"
    DEFAULT_ENABLED = True
    STALE_PENDING_SECONDS = 180

    def __init__(self, bot, records):
        self.bot = bot
        self.records = records
        self.enabled = self.DEFAULT_ENABLED

    async def load(self) -> bool:
        setting = await self.records.find_one("CONFIG", key=self.SETTING_KEY)
        self.enabled = bool(setting.data.get("enabled", self.DEFAULT_ENABLED)) if setting else self.DEFAULT_ENABLED
        return self.enabled

    async def set_enabled(self, enabled: bool) -> bool:
        enabled = bool(enabled)
        setting = await self.records.find_one("CONFIG", key=self.SETTING_KEY)
        data = {"key": self.SETTING_KEY, "enabled": enabled}
        if setting is None:
            await self.records.save("CONFIG", data, status="active")
        else:
            await self.records.update(setting.id, data=data, status="active")
        self.enabled = enabled
        return self.enabled

    async def list_targets(self):
        return await self.records.list("JOIN_WELCOME_TARGET", status="active")

    async def add_target(self, chat_ref: str, *, added_by: int | None = None):
        raw = str(chat_ref or "").strip()
        if not raw:
            raise JoinWelcomeError("Send a public @username or the numeric chat ID.")
        chat_arg = int(raw) if raw.lstrip("-").isdigit() else raw
        try:
            chat = await self.bot.get_chat(chat_arg)
        except TelegramError as exc:
            raise JoinWelcomeError(
                "Telegram could not find that chat. Check the @username/chat ID and make sure the Bot is inside it."
            ) from exc

        chat_type = _value(getattr(chat, "type", ""))
        if chat_type not in {"channel", "group", "supergroup"}:
            raise JoinWelcomeError("Only a Telegram channel, group, or supergroup can be attached.")

        bot_id = getattr(self.bot, "id", None)
        if bot_id is None:
            try:
                bot_id = (await self.bot.get_me()).id
            except TelegramError as exc:
                raise JoinWelcomeError("The Bot identity could not be verified. Try again later.") from exc

        try:
            bot_member = await self.bot.get_chat_member(chat.id, int(bot_id))
        except TelegramError as exc:
            raise JoinWelcomeError(
                "The Bot must be an administrator in that chat so Telegram can send join updates."
            ) from exc
        bot_status = _value(getattr(bot_member, "status", ""))
        if bot_status not in {"administrator", "creator"}:
            raise JoinWelcomeError("Promote the Bot to an administrator in that chat, then attach it again.")

        if chat_type in {"group", "supergroup"} and not _member_right(
            bot_member, "can_send_welcome_messages"
        ):
            raise JoinWelcomeError(
                "In this group, enable the Bot administrator permission 'Send Welcome Messages' and attach it again."
            )
        if chat_type == "channel" and not _member_right(bot_member, "can_invite_users"):
            raise JoinWelcomeError(
                "For a channel, enable the Bot administrator permission 'Invite Users' so it can receive join-request events."
            )

        chat_id = str(chat.id)
        data = {
            "chat_id": chat_id,
            "title": str(getattr(chat, "title", None) or getattr(chat, "username", None) or chat.id)[:160],
            "username": getattr(chat, "username", None),
            "chat_type": chat_type,
            "added_by": int(added_by) if added_by is not None else None,
            "added_at": time.time(),
        }
        record, created = await self.records.save_if_unique(
            "JOIN_WELCOME_TARGET",
            {"chat_id": chat_id},
            data,
            status="active",
        )
        if not created and record.status != "active":
            record = await self.records.update(record.id, data=data, status="active") or record
        return record, created

    async def remove_target(self, chat_ref: str):
        key = _normalize_ref(chat_ref)
        for record in await self.list_targets():
            chat_id = str(record.data.get("chat_id") or "").strip()
            username = _normalize_ref(record.data.get("username"))
            if key in {chat_id, username, "@" + username.lstrip("@")}:
                return await self.records.update(record.id, status="removed")
        return None

    async def is_target_chat(self, chat, force_join_refs=()) -> bool:
        if chat is None or _value(getattr(chat, "type", "")) == "private":
            return False
        chat_id = str(getattr(chat, "id", ""))
        username = _normalize_ref(getattr(chat, "username", None)).lstrip("@")
        for record in await self.list_targets():
            if str(record.data.get("chat_id") or "") == chat_id:
                return True

        for raw in force_join_refs or ():
            ref = _normalize_ref(raw)
            if not ref:
                continue
            if ref.lstrip("-").isdigit():
                if ref == chat_id:
                    return True
            elif username and ref.lstrip("@") == username:
                return True
        return False

    async def _create_event_record(self, user, chat, event_id: str, delivery_mode: str):
        if not self.enabled or user is None or bool(getattr(user, "is_bot", False)):
            return None, False
        user_id = int(user.id)
        chat_id = str(chat.id)
        title = str(getattr(chat, "title", None) or getattr(chat, "username", None) or chat_id)[:160]
        event_key = str(event_id or "").strip()
        if not event_key:
            # Telegram always supplies update_id. This fallback is only for
            # isolated callers and keeps a short duplicate window.
            event_key = f"fallback-{int(time.time() * 1000)}"
        now = time.time()
        record, created = await self.records.save_if_unique(
            "JOIN_WELCOME_DM",
            {"chat_id": chat_id, "user_id": user_id, "event_id": event_key},
            {
                "chat_id": chat_id,
                "chat_title": title,
                "user_id": user_id,
                "event_id": event_key,
                "first_name": str(getattr(user, "first_name", "") or "")[:80],
                "created_at": now,
                "attempts": 0,
                "delivery_mode": delivery_mode,
            },
            status="queued",
        )
        return record, created

    async def send_for_join(self, user, chat, *, event_id: str) -> bool:
        """Send a private-to-member ephemeral message after a normal group join."""
        chat_type = _value(getattr(chat, "type", ""))
        if chat_type not in {"group", "supergroup"}:
            # A normal channel subscription does not create a private-chat
            # permission. Channel join-request links are handled separately.
            return False
        record, created = await self._create_event_record(
            user, chat, event_id, "ephemeral_group_welcome"
        )
        if not created or record is None:
            return False
        return await self._attempt(
            record,
            user,
            str(record.data.get("chat_title") or "the community"),
            expected_status="queued",
            chat_id=int(chat.id),
            ephemeral=True,
            text_kind="joined",
        )

    async def send_for_join_request(
        self, user, chat, user_chat_id: int, *, event_id: str
    ) -> bool:
        """Send a real private DM using Telegram's temporary join-request chat ID."""
        record, created = await self._create_event_record(
            user, chat, event_id, "join_request_private_dm"
        )
        if not created or record is None:
            return False
        return await self._attempt(
            record,
            user,
            str(record.data.get("chat_title") or "the community"),
            expected_status="queued",
            chat_id=int(user_chat_id),
            ephemeral=False,
            text_kind="join_request",
        )

    async def _attempt(
        self,
        record,
        user,
        title: str,
        *,
        expected_status: str,
        chat_id: int,
        ephemeral: bool,
        text_kind: str,
    ) -> bool:
        now = time.time()
        attempts = int(record.data.get("attempts") or 0) + 1
        claimed = await self.records.try_transition(
            record.id,
            expected_status,
            "pending",
            data={"attempts": attempts, "last_attempt_at": now, "last_error": ""},
        )
        if claimed is None:
            return False

        user_record = await self.records.find_one("BOT_USER", user_id=int(user.id))
        if user_record is not None and user_record.data.get("broadcast_opt_out"):
            await self.records.update(
                record.id,
                data={"delivery_note": "User opted out of bot messages."},
                status="opted_out",
            )
            return False

        first_name = esc(str(getattr(user, "first_name", "") or "there")[:80])
        safe_title = esc(title[:160])
        if text_kind == "join_request":
            message = (
                f"👋 <b>Hi, {first_name}!</b>\n\n"
                f"Your request to join <b>{safe_title}</b> has been received. "
                "An administrator will review it."
            )
        else:
            message = (
                f"👋 <b>Welcome, {first_name}!</b>\n\n"
                f"Thanks for joining <b>{safe_title}</b>.\n"
                "You can open the ZEVIX Bot menu with /start to explore giveaways and voting."
            )

        try:
            kwargs = {"chat_id": chat_id, "text": message, "parse_mode": "HTML"}
            if ephemeral:
                kwargs["api_kwargs"] = {
                    "ephemeral_message_parameters": {"receiver_user_id": int(user.id)}
                }
            await self.bot.send_message(**kwargs)
        except Forbidden as exc:
            logger.info(
                "Join welcome was not delivered for user %s in chat %s: %s",
                user.id, record.data.get("chat_id"), type(exc).__name__,
            )
            await self.records.update(
                record.id,
                data={
                    "last_error": type(exc).__name__,
                    "delivery_note": (
                        "Telegram did not permit the private group welcome. Check the Bot's "
                        "'Send Welcome Messages' administrator permission."
                        if ephemeral else "The join-request private-chat window was unavailable or expired."
                    ),
                },
                status="failed",
            )
            return False
        except TelegramError as exc:
            logger.info(
                "Join welcome delivery failed for user %s in chat %s: %s",
                user.id, record.data.get("chat_id"), type(exc).__name__,
            )
            await self.records.update(
                record.id,
                data={"last_error": type(exc).__name__},
                status="failed",
            )
            return False
        except Exception as exc:
            logger.exception("Unexpected join welcome delivery failure")
            await self.records.update(
                record.id,
                data={"last_error": type(exc).__name__},
                status="failed",
            )
            return False

        await self.records.update(
            record.id,
            data={
                "delivered_at": time.time(),
                "delivery_note": "Private group welcome delivered" if ephemeral else "Private join-request DM delivered",
            },
            status="sent",
        )
        return True

    async def deliver_pending(self, user_id: int) -> int:
        """Deliver only legacy queued welcomes after an explicit private /start."""
        if not self.enabled:
            return 0
        user_id = int(user_id)
        user_record = await self.records.find_one("BOT_USER", user_id=user_id)
        if user_record is not None and user_record.data.get("broadcast_opt_out"):
            for item in await self.records.find("JOIN_WELCOME_DM", user_id=user_id):
                if item.status in {"awaiting_start", "queued"}:
                    await self.records.update(
                        item.id,
                        data={"delivery_note": "User opted out of bot messages."},
                        status="opted_out",
                    )
            return 0

        delivered = 0
        user = SimpleNamespace(
            id=user_id,
            first_name=(user_record.data.get("first_name", "") if user_record else "") or "there",
            is_bot=False,
        )
        for record in await self.records.find("JOIN_WELCOME_DM", user_id=user_id):
            if record.status not in {"awaiting_start"}:
                continue
            claimed = await self.records.try_transition(
                record.id, "awaiting_start", "pending",
                data={"attempts": int(record.data.get("attempts") or 0) + 1, "last_attempt_at": time.time()},
            )
            if claimed is None:
                continue
            try:
                await self.bot.send_message(
                    chat_id=user_id,
                    text=(
                        f"👋 <b>Welcome, {esc(user.first_name)}!</b>\n\n"
                        f"Thanks for joining <b>{esc(str(record.data.get('chat_title') or 'the community'))}</b>."
                    ),
                    parse_mode="HTML",
                )
            except TelegramError as exc:
                await self.records.update(
                    record.id,
                    data={"last_error": type(exc).__name__},
                    status="failed",
                )
                continue
            await self.records.update(
                record.id,
                data={"delivered_at": time.time(), "delivery_note": "Delivered after private /start"},
                status="sent",
            )
            delivered += 1
        return delivered

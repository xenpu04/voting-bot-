"""Owner-private moderation details and redacted shared audit summaries.

The Main Owner is the only destination that receives the submitted display
name and full Telegram identity. Shared moderation/log chats receive a case
reference and a masked numeric suffix only. Name moderation affects one
entry; this notifier never bans or restricts an account.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from telegram import Bot, User

from utils.formatting import esc
from utils.keyboards import review_buttons

logger = logging.getLogger("moderation_event_notifier")


class ModerationEventNotifier:
    def __init__(
        self,
        bot: Bot,
        owner_id: int,
        log_chat_id: int | None,
        display_timezone: str = "UTC",
    ):
        self.bot = bot
        self.owner_id = int(owner_id)
        self.log_chat_id = int(log_chat_id) if log_chat_id is not None else None
        try:
            self.timezone = ZoneInfo(display_timezone or "UTC")
        except Exception:
            self.timezone = ZoneInfo("UTC")

    def _now(self) -> str:
        return datetime.now(timezone.utc).astimezone(self.timezone).strftime("%Y-%m-%d %H:%M:%S %Z")

    @staticmethod
    def _masked_id(telegram_id: int) -> str:
        digits = str(abs(int(telegram_id)))
        return f"••••{digits[-4:].zfill(4)}"

    def _build_owner_alert(
        self,
        user: User,
        giveaway_id: str,
        giveaway_title: str,
        category: str,
        submitted_name: str | None = None,
        severity: str = "SEVERE",
        action_text: str = "Entry rejected only; account not banned or blocked.",
    ) -> str:
        full_name = " ".join(
            part for part in (getattr(user, "first_name", ""), getattr(user, "last_name", "")) if part
        ).strip() or "Not provided"
        username = getattr(user, "username", None)
        profile_url = f"https://t.me/{username}" if username else f"tg://user?id={int(user.id)}"
        username_text = f"@{esc(username)}" if username else "Not set"
        language_code = getattr(user, "language_code", None) or "Not provided"
        safe_submitted_name = f"<tg-spoiler>{esc(submitted_name)}</tg-spoiler>" if submitted_name else "[not available]"
        return (
            f"🚨 <b>{esc(severity)} NAME-MODERATION ALERT · OWNER PRIVATE</b>\n\n"
            f"👤 <b>Profile name:</b> {esc(full_name)}\n"
            f"🔖 <b>Username:</b> {username_text}\n"
            f"🆔 <b>Telegram ID:</b> <code>{int(user.id)}</code>\n"
            f"🌐 <b>Language code:</b> {esc(language_code)}\n"
            f"🔗 <b>Profile:</b> <a href=\"{esc(profile_url)}\">Open Telegram profile</a>\n"
            "🕘 <b>Previous-name history:</b> Not provided by Telegram Bot API\n\n"
            f"🎁 <b>Giveaway:</b> {esc(giveaway_title)}\n"
            f"🧾 <b>Giveaway ID:</b> <code>{esc(giveaway_id)}</code>\n"
            f"⚠️ <b>Matched category:</b> {esc(category)}\n"
            f"📝 <b>Submitted name:</b> {safe_submitted_name}\n"
            f"✅ <b>Action:</b> {esc(action_text)}\n"
            f"🕒 <b>Time:</b> {esc(self._now())}"
        )

    def _build_shared_alert(
        self,
        telegram_id: int,
        giveaway_id: str,
        giveaway_title: str,
        category: str,
        severity: str,
        action_text: str,
    ) -> str:
        # Never include submitted text, profile name, username, clickable
        # Telegram profile URL, or a complete Telegram ID in shared chats.
        return (
            f"🛡 <b>{esc(severity)} · MODERATION CASE</b>\n\n"
            f"🎁 <b>Giveaway:</b> {esc(giveaway_title)}\n"
            f"🧾 <b>Giveaway ID:</b> <code>{esc(giveaway_id)}</code>\n"
            f"🔐 <b>Account reference:</b> <code>{self._masked_id(telegram_id)}</code>\n"
            f"⚠️ <b>Category:</b> {esc(category)}\n"
            "📝 <b>Submitted name:</b> Hidden · Main Owner only\n"
            f"✅ <b>Action:</b> {esc(action_text)}\n"
            f"🕒 <b>Time:</b> {esc(self._now())}"
        )

    async def _send_owner_and_shared(self, owner_text: str, shared_text: str, reply_markup=None) -> None:
        # If the configured log destination is the Owner's private chat,
        # send only the detailed Owner version once.
        destinations: list[tuple[int, str]] = []
        if self.log_chat_id is not None and self.log_chat_id != self.owner_id:
            destinations.append((self.log_chat_id, shared_text))
        destinations.append((self.owner_id, owner_text))
        for destination, text in destinations:
            try:
                await self.bot.send_message(
                    chat_id=destination,
                    text=text,
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                    reply_markup=reply_markup,
                )
            except Exception as exc:
                logger.warning("Moderation alert could not be delivered to configured destination %s: %s", destination, exc)

    async def notify_name_rejection(
        self,
        user: User,
        giveaway_id: str,
        giveaway_title: str,
        category: str,
        submitted_name: str | None = None,
        severity: str = "SEVERE",
    ) -> None:
        action = "Entry rejected only; account not banned or blocked."
        owner_text = self._build_owner_alert(
            user=user,
            giveaway_id=giveaway_id,
            giveaway_title=giveaway_title,
            category=category,
            submitted_name=submitted_name,
            severity=severity,
            action_text=action,
        )
        shared_text = self._build_shared_alert(
            telegram_id=user.id,
            giveaway_id=giveaway_id,
            giveaway_title=giveaway_title,
            category=category,
            severity=severity,
            action_text=action,
        )
        await self._send_owner_and_shared(owner_text, shared_text)

    async def notify_name_manual_review(
        self,
        user: User,
        giveaway_id: str,
        giveaway_title: str,
        submitted_name: str,
        participant_id: str,
        category: str = "Ambiguous display-name safety category",
        host_id: int | None = None,
        *,
        skip_chat_ids: set[int] | list[int] | tuple[int, ...] | None = None,
        include_log: bool = True,
    ) -> list[int]:
        """Deliver review controls to the giveaway Owner and host.

        Returns the reviewer chat IDs whose private DMs were actually
        delivered. Callers persist that receipt and retry only missing
        reviewers so a failed send cannot become an invisible case.
        """
        action = "Entry held for human review; account is not banned or blocked."
        owner_text = self._build_owner_alert(
            user=user,
            giveaway_id=giveaway_id,
            giveaway_title=giveaway_title,
            category=category,
            submitted_name=submitted_name,
            severity="MANUAL REVIEW REQUIRED",
            action_text=action,
        )
        host_text = owner_text.replace(
            "MANUAL REVIEW REQUIRED NAME-MODERATION ALERT · OWNER PRIVATE",
            "MANUAL REVIEW REQUIRED NAME-MODERATION ALERT · GIVEAWAY HOST PRIVATE",
        )
        shared_text = self._build_shared_alert(
            telegram_id=user.id,
            giveaway_id=giveaway_id,
            giveaway_title=giveaway_title,
            category=category,
            severity="MANUAL REVIEW REQUIRED",
            action_text=action,
        )
        markup = review_buttons(participant_id)

        try:
            target_host = int(host_id) if host_id is not None else 0
        except (TypeError, ValueError):
            target_host = 0

        skipped = {int(item) for item in (skip_chat_ids or ())}
        reviewer_ids: list[int] = []
        if self.owner_id > 0:
            reviewer_ids.append(self.owner_id)
        if target_host > 0 and target_host not in reviewer_ids:
            reviewer_ids.append(target_host)

        if include_log and self.log_chat_id is not None and self.log_chat_id not in {
            self.owner_id, target_host
        } and self.log_chat_id not in skipped:
            try:
                await self.bot.send_message(
                    chat_id=self.log_chat_id,
                    text=shared_text,
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                    reply_markup=None,
                )
            except Exception as exc:
                logger.warning(
                    "Redacted moderation summary could not be delivered to log destination %s for giveaway %s: %s",
                    self.log_chat_id, giveaway_id, exc,
                )

        delivered: list[int] = []
        for destination in reviewer_ids:
            if destination in skipped:
                continue
            text = host_text if destination == target_host and destination != self.owner_id else owner_text
            try:
                await self.bot.send_message(
                    chat_id=destination,
                    text=text,
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                    reply_markup=markup,
                )
                delivered.append(destination)
            except Exception as exc:
                logger.warning(
                    "Manual participant review card could not be delivered to reviewer %s for giveaway %s: %s",
                    destination, giveaway_id, exc,
                )
        return delivered

    async def notify_manual_name_rejection(
        self,
        telegram_id: int,
        giveaway_id: str,
        giveaway_title: str,
        submitted_name: str,
    ) -> None:
        timestamp = self._now()
        owner_text = (
            "🛡 <b>MANUAL NAME-MODERATION REJECTION · OWNER PRIVATE</b>\n\n"
            f"🔗 <b>Profile:</b> <a href=\"tg://user?id={int(telegram_id)}\">Open Telegram profile</a>\n"
            f"🆔 <b>Telegram ID:</b> <code>{int(telegram_id)}</code>\n"
            f"🎁 <b>Giveaway:</b> {esc(giveaway_title)}\n"
            f"🧾 <b>Giveaway ID:</b> <code>{esc(giveaway_id)}</code>\n"
            f"📝 <b>Submitted name:</b> <tg-spoiler>{esc(submitted_name)}</tg-spoiler>\n"
            "✅ <b>Action:</b> Entry rejected and removed from voting; account not banned.\n"
            f"🕒 <b>Time:</b> {esc(timestamp)}"
        )
        shared_text = (
            "🛡 <b>MANUAL NAME-MODERATION REJECTION · MODERATION CASE</b>\n\n"
            f"🎁 <b>Giveaway:</b> {esc(giveaway_title)}\n"
            f"🧾 <b>Giveaway ID:</b> <code>{esc(giveaway_id)}</code>\n"
            f"🔐 <b>Account reference:</b> <code>{self._masked_id(telegram_id)}</code>\n"
            "📝 <b>Submitted name:</b> Hidden · Main Owner only\n"
            "✅ <b>Action:</b> Entry rejected and removed from voting; account not banned.\n"
            f"🕒 <b>Time:</b> {esc(timestamp)}"
        )
        await self._send_owner_and_shared(owner_text, shared_text)

    async def notify_severe_name_rejection(
        self,
        user: User,
        giveaway_id: str,
        giveaway_title: str,
        category: str,
        submitted_name: str | None = None,
    ) -> None:
        """Backward-compatible wrapper for severe-name rejection callers."""
        await self.notify_name_rejection(
            user=user,
            giveaway_id=giveaway_id,
            giveaway_title=giveaway_title,
            category=category,
            submitted_name=submitted_name,
            severity="SEVERE",
        )

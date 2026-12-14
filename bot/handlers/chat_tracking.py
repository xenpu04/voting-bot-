"""Track the Telegram Bot's own presence and permissions in observed chats.

This handler intentionally consumes only my_chat_member updates. It records
where the Bot has actually been added and alerts the configured owner when
its membership or administrator permissions are lost. It does not attempt
to enumerate Telegram groups or arbitrary chat members.
"""
from __future__ import annotations

import logging
import time
from telegram import Update
from telegram.ext import ContextTypes
from telegram.error import TelegramError

from utils.formatting import esc

logger = logging.getLogger("chat_tracking")

PRESENT_STATUSES = {"member", "administrator", "creator"}
ADMIN_STATUSES = {"administrator", "creator"}
PERMISSION_FIELDS = (
    "can_manage_chat",
    "can_change_info",
    "can_post_messages",
    "can_edit_messages",
    "can_delete_messages",
    "can_invite_users",
    "can_restrict_members",
    "can_pin_messages",
    "can_manage_topics",
    "can_promote_members",
    "can_manage_video_chats",
    "can_send_messages",
    "can_send_photos",
    "can_send_videos",
    "can_send_documents",
)


def _status(member) -> str:
    value = getattr(member, "status", "unknown")
    return str(getattr(value, "value", value)).lower().split(".")[-1]


async def track_my_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Persist the Bot's own chat status and sync a compact inventory to Creator."""
    event = update.my_chat_member
    if event is None:
        return

    chat = event.chat
    old_member = event.old_chat_member
    new_member = event.new_chat_member
    old_status = _status(old_member)
    new_status = _status(new_member)
    is_present = new_status in PRESENT_STATUSES
    is_admin = new_status in ADMIN_STATUSES
    actor = getattr(event, "from_user", None) or update.effective_user

    permissions = {
        field: bool(getattr(new_member, field, False))
        for field in PERMISSION_FIELDS
        if hasattr(new_member, field)
    }
    member_count = None
    if is_present:
        try:
            member_count = await context.bot.get_chat_member_count(chat.id)
        except TelegramError as exc:
            logger.info("Could not read member count for observed chat %s: %s", chat.id, exc)

    chat_data = {
        "chat_id": str(chat.id),
        "chat_type": str(chat.type),
        "title": str(getattr(chat, "title", None) or getattr(chat, "username", None) or chat.id)[:160],
        "username": getattr(chat, "username", None),
        "bot_status": new_status,
        "bot_is_present": is_present,
        "bot_is_admin": is_admin,
        "member_count": member_count,
        "permissions": permissions,
        "last_observed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "last_actor_telegram_user_id": int(actor.id) if actor is not None else None,
    }
    record_status = "active" if is_present else "removed"
    records = context.bot_data["records"]
    existing = await records.find_one("TRACKED_CHAT", chat_id=str(chat.id))

    if existing is None:
        record, _created = await records.save_if_unique(
            "TRACKED_CHAT",
            {"chat_id": str(chat.id)},
            chat_data,
            status=record_status,
        )
    else:
        record = await records.update(existing.id, data=chat_data, status=record_status)

    creator_sync = context.bot_data.get("creator_sync")
    if creator_sync is not None and record is not None:
        try:
            await creator_sync.enqueue_tracked_chat(record)
        except Exception:
            logger.exception("Could not queue observed-chat projection for %s", chat.id)

    lost_admin = old_status in ADMIN_STATUSES and not is_admin
    removed = old_status in PRESENT_STATUSES and not is_present
    added_without_admin = old_status not in PRESENT_STATUSES and is_present and not is_admin

    if removed or lost_admin or added_without_admin:
        owner_id = context.bot_data.get("owner_id")
        if owner_id:
            if removed:
                heading = "BOT REMOVED FROM CHAT"
                detail = f"The Bot's new membership status is <code>{esc(new_status)}</code>."
            elif lost_admin:
                heading = "BOT ADMIN RIGHTS LOST"
                detail = f"The Bot is still present, but its new status is <code>{esc(new_status)}</code>."
            else:
                heading = "BOT ADDED WITHOUT ADMIN RIGHTS"
                detail = "The Bot can observe this chat but may not be able to manage or publish there."
            try:
                await context.bot.send_message(
                    chat_id=int(owner_id),
                    text=(
                        f"⚠️ <b>{heading}</b>\n\n"
                        f"<b>Chat:</b> {esc(chat_data['title'])}\n"
                        f"<b>Type:</b> {esc(chat_data['chat_type'])}\n"
                        f"<b>Chat ID:</b> <code>{esc(chat_data['chat_id'])}</code>\n"
                        f"<b>Bot status:</b> <code>{esc(new_status)}</code>\n"
                        f"{detail}"
                    ),
                    parse_mode="HTML",
                )
            except TelegramError as exc:
                logger.info("Could not send observed-chat alert to Owner: %s", exc)

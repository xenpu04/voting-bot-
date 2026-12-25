"""Private user complaint submission and Owner review inbox."""
from __future__ import annotations

import logging
import time

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import TelegramError
from telegram.ext import ContextTypes

from config import CONFIG
from security.callbacks import decode, encode
from utils.formatting import esc
from utils.helpers import clear_awaiting_states
from utils.small_caps import sc


log = logging.getLogger(__name__)
MAX_COMPLAINT_LENGTH = 2000
MAX_REPLY_LENGTH = 2000
COMPLAINT_COOLDOWN_SECONDS = 60
COMPLAINT_DAILY_LIMIT = 5


def _user_profile_keyboard(user_id: int) -> InlineKeyboardMarkup:
    """Use Telegram's numeric-ID deep link so the profile button survives username changes/removal."""
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(
            sc("👤 OPEN USER PROFILE"),
            url=f"tg://user?id={int(user_id)}",
        )
    ]])


def _cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(sc("✕ CANCEL"), callback_data=encode("complaint", "cancel"))
    ]])


async def complaint_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Open or cancel the private complaint composer."""
    query = update.callback_query
    user = update.effective_user
    message = getattr(query, "message", None)
    if user is None or message is None or getattr(message.chat, "type", None) != "private":
        await query.answer("Please open the bot in a private chat to submit a complaint.", show_alert=True)
        return

    _, args = decode(query.data or "")
    action = args[0] if args else ""
    if action == "start":
        clear_awaiting_states(context.user_data)
        context.user_data["awaiting_complaint"] = True
        await query.answer()
        await message.reply_text(
            f"<b>{sc('COMPLAINT BOX')}</b>\n\n"
            "Report any Bot issue, error, voting/giveaway problem or other difficulty. "
            "Describe what happened in one text message. Include a giveaway ID or channel "
            "when relevant so the Owner can investigate.\n\n"
            "Do not include passwords, API keys or other login secrets. "
            f"Maximum length: <b>{MAX_COMPLAINT_LENGTH} characters</b>.",
            parse_mode="HTML",
            reply_markup=_cancel_keyboard(),
        )
        return

    if action == "cancel":
        context.user_data.pop("awaiting_complaint", None)
        await query.answer("Complaint submission cancelled.")
        await query.edit_message_text("Complaint submission cancelled.")
        return

    await query.answer("This complaint action is no longer available.", show_alert=True)


async def handle_complaint_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Persist one complaint from a private user message and notify the Owner."""
    if not context.user_data.get("awaiting_complaint"):
        return False

    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if message is None or user is None:
        return True
    if chat is None or getattr(chat, "type", None) != "private":
        return True

    text = str(getattr(message, "text", "") or "").strip()
    if not text:
        await message.reply_text("Please send your complaint as a text message.")
        return True
    if len(text) > MAX_COMPLAINT_LENGTH:
        await message.reply_text(
            f"Your complaint is too long. Please keep it under {MAX_COMPLAINT_LENGTH} characters."
        )
        return True

    records = context.bot_data.get("records")
    if records is None:
        await message.reply_text("Complaint submission is temporarily unavailable. Please try again later.")
        return True

    now = time.time()
    previous = await records.find("USER_COMPLAINT", user_id=int(user.id))
    timestamps = [
        float(item.data.get("submitted_at") or item.created_at)
        for item in previous
    ]
    if timestamps and now - max(timestamps) < COMPLAINT_COOLDOWN_SECONDS:
        await message.reply_text("Please wait a minute before sending another complaint.")
        return True
    if sum(1 for stamp in timestamps if now - stamp < 86400) >= COMPLAINT_DAILY_LIMIT:
        await message.reply_text("You have reached the daily complaint limit. Please try again tomorrow.")
        return True

    first_name = str(getattr(user, "first_name", "") or "").strip()[:80]
    username = str(getattr(user, "username", "") or "").strip().lstrip("@")[:64]
    record = await records.save(
        "USER_COMPLAINT",
        {
            "user_id": int(user.id),
            "first_name": first_name,
            "last_name": str(getattr(user, "last_name", "") or "").strip()[:80],
            "username": username,
            "profile_link": f"tg://user?id={int(user.id)}",
            "text": text,
            "submitted_at": now,
            "owner_notified": False,
        },
        status="pending",
    )

    last_name = str(getattr(user, "last_name", "") or "").strip()[:80]
    display_name = " ".join(part for part in (first_name, last_name) if part) or "Telegram user"
    username_line = f"Username: @{esc(username)}\n" if username else ""
    profile_link = f"tg://user?id={int(user.id)}"
    owner_text = (
        f"<b>{sc('NEW USER COMPLAINT')}</b>\n\n"
        f"Complaint ID: <code>{esc(record.id)}</code>\n"
        f"Name: {esc(display_name)}\n"
        f"{username_line}"
        f"Telegram ID: <code>{int(user.id)}</code>\n"
        f'<a href="{profile_link}">Open user profile</a>\n\n'
        f"<b>Complaint / Issue</b>\n<blockquote>{esc(text)}</blockquote>\n\n"
        f"Review: <code>/admin complaints view {esc(record.id)}</code>\n"
        f"Reply: <code>/admin complaints reply {esc(record.id)} Your message</code>\n"
        f"Close: <code>/admin complaints close {esc(record.id)}</code>"
    )
    notified = False
    try:
        await context.bot.send_message(
            chat_id=CONFIG.owner_id,
            text=owner_text,
            parse_mode="HTML",
            reply_markup=_user_profile_keyboard(int(user.id)),
        )
        notified = True
    except Exception as exc:
        log.warning("Could not DM Owner about complaint %s (%s).", record.id, type(exc).__name__)

    try:
        await records.update(
            record.id,
            data={
                "owner_notified": notified,
                "owner_notified_at": time.time() if notified else None,
            },
        )
    except Exception:
        log.warning("Could not update Owner notification state for complaint %s.", record.id)

    audit = context.bot_data.get("audit_service")
    if audit is not None:
        try:
            await audit.log("user_complaint_submitted", int(user.id), details={"complaint_id": record.id})
        except Exception:
            log.warning("Could not write audit entry for complaint %s.", record.id)

    context.user_data.pop("awaiting_complaint", None)
    await message.reply_text(
        f"✅ Your complaint has been submitted.\nReference: <code>{esc(record.id)}</code>\n"
        "The Owner can review it from the complaint inbox.",
        parse_mode="HTML",
    )
    return True


async def complaints_admin_cmd(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    rest: list[str],
) -> None:
    """Main-Owner-only complaint inbox: list, view, reply to one user, and close."""
    message = getattr(update, "effective_message", None)
    user = update.effective_user
    chat = update.effective_chat
    if message is None or user is None or chat is None:
        return
    if getattr(chat, "type", None) != "private" or int(user.id) != int(CONFIG.owner_id):
        await message.reply_text("Only the main Owner can open the complaint inbox in a private chat.")
        return

    records = context.bot_data.get("records")
    if records is None:
        await message.reply_text("Complaint storage is not ready.")
        return

    action = str(rest[0]).lower() if rest else "list"
    if action == "list":
        pending = await records.list("USER_COMPLAINT", status="pending")
        replied = await records.list("USER_COMPLAINT", status="replied")
        items = sorted([*pending, *replied], key=lambda item: item.created_at, reverse=True)
        if not items:
            await message.reply_text("There are no open or replied user complaints.")
            return
        lines = [
            f"<b>{sc('USER COMPLAINTS')}</b>",
            f"Awaiting reply: <b>{len(pending)}</b> · Replied: <b>{len(replied)}</b>",
            "Use <code>/admin complaints view ID</code> to read a complaint.",
            "",
        ]
        for item in items[:10]:
            preview = str(item.data.get("text") or "").replace("\n", " ")[:160]
            lines.append(
                f"• <code>{esc(item.id)}</code> · <b>{esc(item.status.upper())}</b> · "
                f"User <code>{int(item.data.get('user_id') or 0)}</code>\n{esc(preview)}"
            )
        if len(items) > 10:
            lines.append(f"\nShowing the newest 10 of {len(items)} open/replied complaints.")
        await message.reply_text("\n".join(lines), parse_mode="HTML")
        return

    if action == "view" and len(rest) == 2:
        record = await records.get(str(rest[1]))
        if record is None or record.type != "USER_COMPLAINT":
            await message.reply_text("Complaint not found.")
            return
        user_id = int(record.data.get("user_id") or 0)
        username = str(record.data.get("username") or "").strip()
        first_name = str(record.data.get("first_name") or "").strip()
        last_name = str(record.data.get("last_name") or "").strip()
        display_name = " ".join(part for part in (first_name, last_name) if part) or "Telegram user"
        username_line = f"Username: @{esc(username)}\n" if username else ""
        reply_text = str(record.data.get("reply_text") or "").strip()
        reply_section = (
            f"\n\n<b>Last reply sent</b>\n<blockquote>{esc(reply_text)}</blockquote>"
            if reply_text else ""
        )
        await message.reply_text(
            f"<b>{sc('COMPLAINT DETAILS')}</b>\n"
            f"ID: <code>{esc(record.id)}</code>\n"
            f"Status: <b>{esc(record.status)}</b>\n"
            f"Name: {esc(display_name)}\n"
            f"{username_line}"
            f"Telegram ID: <code>{user_id}</code>\n"
            f'<a href="tg://user?id={user_id}">Open user profile</a>\n\n'
            f"<b>Complaint / Issue</b>\n<blockquote>{esc(str(record.data.get('text') or ''))}</blockquote>"
            f"{reply_section}\n\n"
            f"Reply: <code>/admin complaints reply {esc(record.id)} Your message</code>\n"
            f"Close: <code>/admin complaints close {esc(record.id)}</code>",
            parse_mode="HTML",
            reply_markup=_user_profile_keyboard(user_id) if user_id else None,
        )
        return

    if action == "reply" and len(rest) >= 3:
        complaint_id = str(rest[1]).strip()
        reply_text = " ".join(str(part) for part in rest[2:]).strip()
        if not reply_text or len(reply_text) > MAX_REPLY_LENGTH:
            await message.reply_text(f"Reply must contain 1–{MAX_REPLY_LENGTH} characters.")
            return
        record = await records.get(complaint_id)
        if record is None or record.type != "USER_COMPLAINT":
            await message.reply_text("Complaint not found. No message was sent.")
            return
        if record.status == "closed":
            await message.reply_text("This complaint is closed. Reopen it before replying.")
            return
        target_id = int(record.data.get("user_id") or 0)
        if target_id <= 0 or target_id == int(CONFIG.owner_id):
            await message.reply_text("The complaint has no valid reply recipient. No message was sent.")
            return

        # The destination is taken only from this selected complaint record.
        # Never broadcast, loop over hosts, or use a username supplied in chat.
        try:
            await context.bot.send_message(
                chat_id=target_id,
                text=(
                    f"<b>{sc('REPLY FROM ZEVIX SUPPORT')}</b>\n\n"
                    f"Regarding complaint <code>{esc(record.id)}</code>:\n"
                    f"<blockquote>{esc(reply_text)}</blockquote>"
                ),
                parse_mode="HTML",
            )
        except TelegramError as exc:
            log.warning("Could not send complaint reply %s to user %s (%s).", complaint_id, target_id, type(exc).__name__)
            await message.reply_text(
                "Telegram could not deliver this reply to the selected user. "
                "The complaint remains unchanged; check whether the user can receive bot messages."
            )
            return

        updated = await records.update(
            record.id,
            status="replied",
            data={
                "reply_text": reply_text,
                "replied_at": time.time(),
                "replied_by": int(user.id),
                "reply_recipient_id": target_id,
            },
        )
        if updated is None:
            await message.reply_text(
                "The reply was sent to the selected user, but the complaint record could not be updated. "
                "Check the record before sending another reply."
            )
            return
        audit = context.bot_data.get("audit_service")
        if audit is not None:
            try:
                await audit.log(
                    "user_complaint_replied",
                    int(user.id),
                    details={"complaint_id": record.id, "recipient_id": target_id},
                )
            except Exception:
                log.warning("Could not write audit entry for complaint reply %s.", record.id)
        await message.reply_text(
            f"Reply sent privately to the user linked to complaint <code>{esc(record.id)}</code> "
            f"(<code>{target_id}</code>). Status: <b>REPLIED</b>.",
            parse_mode="HTML",
        )
        return

    if action == "close" and len(rest) == 2:
        record = await records.get(str(rest[1]))
        if record is None or record.type != "USER_COMPLAINT":
            await message.reply_text("Complaint not found.")
            return
        if record.status not in {"pending", "replied"}:
            await message.reply_text("This complaint is already closed or unavailable.")
            return
        closed = await records.try_transition(
            record.id,
            record.status,
            "closed",
            data={"closed_by": int(user.id), "closed_at": time.time()},
        )
        if closed is None:
            await message.reply_text("This complaint has already changed or is unavailable.")
            return
        await message.reply_text(f"Complaint <code>{esc(record.id)}</code> marked as closed.", parse_mode="HTML")
        return

    await message.reply_text(
        "Usage:\n"
        "<code>/admin complaints</code>\n"
        "<code>/admin complaints view ID</code>\n"
        "<code>/admin complaints reply ID Your message</code>\n"
        "<code>/admin complaints close ID</code>",
        parse_mode="HTML",
    )

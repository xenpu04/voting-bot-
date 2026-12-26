"""
handlers/start.py — /start, mandatory membership gate, and home menu.

REWRITTEN:
  - /start now actually enforces the mandatory required-channel
    subscription (spec: "MANDATORY CHANNEL SUBSCRIPTION BEFORE BOT
    ACCESS") before showing anything else. Previously there was no
    membership check here at all — every user, member or not, went
    straight to the home menu.
  - The unfinished Settings screen ("aren't configurable yet... a good
    next feature to add") is gone, along with its home-menu button.
  - Leaderboard is no longer offered as a home-menu button (it's
    event-level only, reached from inside a giveaway).
"""
from __future__ import annotations
import time
import logging
from utils.telegram_helpers import safe_edit
from telegram import Update
from telegram.error import BadRequest, TelegramError
from telegram.ext import ContextTypes
from config import CONFIG
from services.membership_service import MembershipService
from utils.formatting import home_menu_text, premium_status_text, heading, esc
from utils.small_caps import sc
from utils.keyboards import home_menu, back_home, welcome_banner_menu, membership_gate_keyboard


log = logging.getLogger(__name__)


async def _send_home(update, user, *, banner_file_id: str | None = None):
    """Home menu, with the welcome banner when one is usable.

    Raises TelegramError if the banner file_id is rejected — the caller
    handles that and falls back to text."""
    text = home_menu_text(user.first_name or user.username or "there")
    if banner_file_id:
        await update.message.reply_photo(
            photo=banner_file_id, caption=text,
            parse_mode="HTML", reply_markup=welcome_banner_menu(
                CONFIG.creator_webapp_url,
                is_owner=(user.id == CONFIG.owner_id and update.effective_chat.type == "private"),
            ),
        )
    else:
        await update.message.reply_text(
            text, parse_mode="HTML",
            reply_markup=home_menu(
                CONFIG.creator_webapp_url,
                is_owner=(user.id == CONFIG.owner_id and update.effective_chat.type == "private"),
            ),
        )


def _join_url() -> str:
    channel = CONFIG.required_channel
    return f"https://t.me/{channel.lstrip('@')}"


async def _track_bot_user(context: ContextTypes.DEFAULT_TYPE, user, chat_type: str = "private") -> None:
    """Records that this Telegram user has started the bot at least once
    (spec: /admin broadcast targets exactly this list — every DM the bot
    can legally message, and nothing else). Deliberately recorded here,
    at the very top of /start, BEFORE the mandatory-channel membership
    gate below — someone who hasn't joined the required channel yet has
    still started the bot and should still be broadcastable to; gating
    the tracking on membership would silently exclude them.

    Idempotent: a returning user just gets last_seen_at refreshed, never
    a duplicate record (save_if_unique is keyed on user_id)."""
    # Only a private /start proves the user opened a direct conversation
    # where the Bot is allowed to initiate a future broadcast.
    if str(chat_type).lower() != "private":
        return
    records = context.bot_data.get("records")
    if records is None:
        return
    now = time.time()
    rec, created = await records.save_if_unique(
        "BOT_USER",
        unique_fields={"user_id": user.id},
        data={
            "user_id": user.id,
            "username": user.username,
            "first_name": getattr(user, "first_name", "") or "",
            "last_name": getattr(user, "last_name", "") or "",
            "first_seen_at": now,
            "last_seen_at": now,
        },
    )
    if not created:
        await records.update(rec.id, data={
            "last_seen_at": now,
            "username": user.username,
            "first_name": getattr(user, "first_name", "") or "",
            "last_name": getattr(user, "last_name", "") or "",
            "broadcast_unreachable": False,
            "broadcast_unreachable_at": None,
        })


def _gate_text(failed: bool = False, unavailable: bool = False) -> str:
    if unavailable:
        return (
            f"{heading('🔒', 'MEMBERSHIP CHECK UNAVAILABLE')}\n\n"
            "Telegram could not verify your membership right now. "
            "Your access has not been approved or denied. Please retry shortly."
        )
    if failed:
        return (
            f"{heading('🔒', 'ACCESS REQUIRED')}\n\n"
            f"❌ You haven't joined the channel yet.\n\n"
            f"Please join the channel first, then tap Check Membership again."
        )
    return (
        f"{heading('🔒', 'ACCESS REQUIRED')}\n\n"
        f"Please join our official channel to use the bot."
    )


async def _membership_status(context: ContextTypes.DEFAULT_TYPE, user_id: int) -> str:
    membership_service: MembershipService = context.bot_data["membership_service"]
    status, _details = await membership_service.check_membership_of_all(
        user_id, [CONFIG.required_channel]
    )
    return status


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    await _track_bot_user(
        context, user, getattr(getattr(update, "effective_chat", None), "type", "private")
    )

    # Referral and Creator Studio deep-links are not giveaway IDs.
    # Registration is idempotent; the inviter's reward is only issued after
    # this user gets their first approved giveaway entry.
    launch_new_giveaway = False
    launch_channels = False
    # Vote deep-links must reach the vote-specific gate below. That gate
    # checks the global channel plus this exact giveaway's own Force-Join
    # channels and hosting channel together, instead of prompting for the
    # global channel first and the campaign channel in a second step.
    is_vote_deep_link = bool(
        context.args and str(context.args[0]).strip().startswith("vote_")
    )
    if context.args:
        start_parameter = str(context.args[0]).strip()
        if start_parameter.startswith("ref_"):
            raw_referrer = start_parameter[4:]
            if raw_referrer.isdigit():
                community = context.bot_data.get("community_service")
                if community is not None:
                    try:
                        await community.register_referral(int(raw_referrer), int(user.id))
                    except Exception:
                        log.warning("Referral attribution could not be saved for user %s", user.id)
            context.args = []
        elif start_parameter in {"creator", "home", "menu"}:
            context.args = []
        elif start_parameter in {"creategiveaway", "newgiveaway"}:
            context.args = []
            launch_new_giveaway = True
        elif start_parameter == "channels":
            context.args = []
            launch_channels = True

    # Deliver a saved join greeting as soon as the user opens the Bot in private.
    # Telegram requires this private /start before a Bot can initiate a DM.
    # This runs before Force-Join gating, so it also works while the gate screen is shown.
    welcome_service = context.bot_data.get("join_welcome_service")
    if welcome_service is not None and getattr(getattr(update, "effective_chat", None), "type", "") == "private":
        try:
            await welcome_service.deliver_pending(int(user.id))
        except Exception:
            log.exception("Could not deliver pending Force-Join welcome for user %s", user.id)

    # Real, live Telegram verification — never assume a click means the
    # user actually joined.
    membership_status = (
        "member"
        if user.id == CONFIG.owner_id or is_vote_deep_link
        else await _membership_status(context, user.id)
    )
    if membership_status != "member":
        # Preserve a deep-link giveaway id (if any) so that once membership
        # is verified, the user lands in the giveaway they actually opened.
        if context.args:
            context.user_data["pending_deep_link"] = context.args[0]
        await update.message.reply_text(
            _gate_text(unavailable=membership_status == "unknown"),
            parse_mode="HTML", reply_markup=membership_gate_keyboard(_join_url())
        )
        return

    if launch_new_giveaway:
        from handlers.giveaway_wizard import start_wizard
        await start_wizard(update, context)
        return

    if launch_channels:
        from handlers.channel import channels_cmd
        await channels_cmd(update, context)
        return

    if context.args:
        from handlers.participant import join_cmd
        await join_cmd(update, context)
        return

    records = context.bot_data.get("records")
    banner = await records.find_one("CONFIG", key="welcome_banner") if records else None

    banner_file_id = banner.data.get("file_id") if banner else None

    try:
        await _send_home(update, user, banner_file_id=banner_file_id)
    except TelegramError as exc:
        # A stored banner file_id can stop working — most often because
        # the BOT TOKEN changed (file_ids are tied to the bot that first
        # received the file and never transfer between bots), or because
        # the original photo was deleted. Telegram then answers
        # "Wrong file identifier/HTTP URL specified" and, without this
        # guard, /start hard-fails for EVERY user until an admin notices.
        #
        # So: fall back to the text home menu, retire the dead file_id so
        # the next /start doesn't repeat the failure, and tell the owner
        # once with the fix. Never let a cosmetic banner block bot access.
        if not banner_file_id:
            raise   # not a banner problem — let the error handler report it
        log.warning("Welcome banner file_id rejected by Telegram: %s", exc)

        if records and banner:
            # Clearing file_id (not just flagging the status) is what
            # actually stops the retry: find_one() matches on data fields
            # only and ignores status, so a "broken" record would still be
            # picked up on the next /start. update() merges into existing
            # data, so the "key" field is preserved and /admin banner will
            # still find and reuse this same record on re-upload.
            await records.update(banner.id, data={"file_id": ""}, status="broken")

        await _send_home(update, user)

        try:
            await context.bot.send_message(
                chat_id=CONFIG.owner_id,
                text=(
                    "⚠️ <b>Welcome banner could not be sent</b>\n\n"
                    "Telegram rejected the stored banner image, so /start is "
                    "showing the text menu instead.\n\n"
                    "This usually means the bot token changed — image IDs "
                    "don't carry over between bots.\n\n"
                    "Fix: send <code>/admin banner</code> and upload the image again."
                ),
                parse_mode="HTML",
            )
        except TelegramError:
            pass    # owner DM is a courtesy; never let it break /start



async def ownercheck_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Show the caller's own Telegram ID and whether it matches OWNER_ID.

    This is deliberately private-chat-only and never reveals the configured
    Owner ID to another user. It helps diagnose missing Owner-only controls
    without exposing credentials or administrative identifiers.
    """
    user = update.effective_user
    chat = update.effective_chat
    if user is None or chat is None or chat.type != "private":
        await update.effective_message.reply_text(
            "Please run /ownercheck in the bot's private chat."
        )
        return

    matched = user.id == CONFIG.owner_id
    if matched:
        text = (
            "✅ <b>OWNER ID MATCHED</b>\n\n"
            f"Your Telegram ID: <code>{user.id}</code>\n"
            "This account matches the configured OWNER_ID.\n"
            "Send /start again to refresh the private Owner Panel button."
        )
    else:
        text = (
            "❌ <b>OWNER ID DOES NOT MATCH</b>\n\n"
            f"Your Telegram ID: <code>{user.id}</code>\n"
            "Railway's current OWNER_ID is different from this account.\n\n"
            "In Railway → zevix-bot → Variables, set OWNER_ID to the exact "
            "number shown above, save, and redeploy the Bot.\n"
            "Do not post this ID in public chats."
        )
    await update.effective_message.reply_text(text, parse_mode="HTML")


async def check_membership_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user = update.effective_user
    try:
        await query.answer("Checking membership…")
    except BadRequest:
        pass

    membership_status = "member" if user.id == CONFIG.owner_id else await _membership_status(context, user.id)
    if membership_status != "member":
        unknown = membership_status == "unknown"
        await safe_edit(
            query, _gate_text(failed=not unknown, unavailable=unknown), parse_mode="HTML",
            reply_markup=membership_gate_keyboard(_join_url()),
        )
        return

    pending = context.user_data.pop("pending_deep_link", None)
    if pending:
        from handlers.participant import join_cmd
        context.args = [pending]
        await join_cmd(update, context, message=query.message)
        return

    await safe_edit(
        query,
        "✅ Membership verified.\n\n" + home_menu_text(user.first_name or user.username or "there"),
        parse_mode="HTML",
        reply_markup=home_menu(
            CONFIG.creator_webapp_url,
            is_owner=(user.id == CONFIG.owner_id and query.message.chat.type == "private"),
        ),
    )


async def home_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user = update.effective_user
    await safe_edit(query, 
        home_menu_text(user.first_name or user.username or "there"),
        parse_mode="HTML",
        reply_markup=home_menu(
            CONFIG.creator_webapp_url,
            is_owner=(user.id == CONFIG.owner_id and query.message.chat.type == "private"),
        ),
    )


async def giveaways_menu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    from utils.keyboards import giveaways_submenu
    await safe_edit(query, 
        heading("🎁", "GIVEAWAYS") + "\n\nWhat would you like to do?",
        parse_mode="HTML",
        reply_markup=giveaways_submenu(),
    )


async def profile_menu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    premium = context.bot_data["premium_service"]
    acc = await premium.get_account(update.effective_user.id)
    active = await premium.is_active(update.effective_user.id)
    user = update.effective_user

    full_name = f"{user.first_name or ''} {user.last_name or ''}".strip()
    lines = [heading("👤", "Profile"), "", f"{sc('Name')}: {esc(full_name) or '—'}"]
    if user.username:
        lines.append(f"{sc('Username')}: @{esc(user.username)}")
    lines.append(f"🆔 {sc('User ID')}: <code>{user.id}</code>")
    lines.append("")
    lines.append(premium_status_text(
        active, acc.data.get("plan_id") if acc else None,
        acc.data.get("started_at") if acc else None,
        acc.data.get("expires_at") if acc else None,
    ))
    await safe_edit(query, "\n".join(lines), parse_mode="HTML", reply_markup=back_home())

async def stop_broadcast_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Let a user opt out of future Bot DMs."""
    user = update.effective_user
    if user is None or getattr(update.effective_chat, "type", "") != "private":
        if update.effective_message:
            await update.effective_message.reply_text("Use this command in the Bot's private chat.")
        return
    records = context.bot_data.get("records")
    record = await records.find_one("BOT_USER", user_id=int(user.id)) if records else None
    if record is None:
        await update.effective_message.reply_text("No broadcast subscription is recorded for this account.")
        return
    await records.update(record.id, data={"broadcast_opt_out": True, "broadcast_opt_out_at": time.time()})
    await update.effective_message.reply_text("✅ You have opted out of future broadcast messages.")


async def start_broadcast_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Re-enable future Bot DMs after the user explicitly starts a private chat."""
    user = update.effective_user
    if user is None or getattr(update.effective_chat, "type", "") != "private":
        if update.effective_message:
            await update.effective_message.reply_text("Use this command in the Bot's private chat.")
        return
    records = context.bot_data.get("records")
    if records is None:
        return
    record = await records.find_one("BOT_USER", user_id=int(user.id))
    if record is None:
        await _track_bot_user(context, user, "private")
        record = await records.find_one("BOT_USER", user_id=int(user.id))
    if record is None:
        await update.effective_message.reply_text("Could not update your broadcast preference.")
        return
    await records.update(record.id, data={
        "broadcast_opt_out": False,
        "broadcast_opt_out_at": None,
        "broadcast_unreachable": False,
        "broadcast_unreachable_at": None,
    })
    await update.effective_message.reply_text("✅ Broadcast messages are enabled again.")

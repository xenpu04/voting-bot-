"""
handlers/giveaway_wizard.py

Creation is a guided flow: after choosing a host channel, the host enters
title, optional description/prize, duration, minimum votes, winner count,
and this campaign's voting rule. The chosen host channel is always explicit: every Create tap shows a channel picker
(host_channel_picker_keyboard) and, for a Premium host with more than one
connected channel, an optional extra tap to set a separate join-gate
channel — see start_wizard's docstring below for the full flow. Pressing
Create never silently reuses whatever channel was active before; the host
always makes that choice for the giveaway they're creating right now.

No channel announcement is posted automatically on creation either — the
old "Join & Vote" channel post was a second, redundant way to enter a
giveaway. The single supported way in is the generated link itself, which
the host shares however they like (a Share button is provided).
"""
from __future__ import annotations
import logging
from telegram import Update
from telegram.ext import ContextTypes
from config import CONFIG
from services.giveaway_service import GiveawayService
from services.channel_service import ChannelError
from security.callbacks import decode
from utils.formatting import (
    heading, host_requires_channel_text, host_pick_channel_text,
    host_pick_join_channel_text, channel_error_text, esc, fmt_time,
)
from utils.helpers import clear_awaiting_states
from utils.keyboards import (
    share_giveaway_keyboard, add_channel_keyboard, channel_error_keyboard,
    host_channel_picker_keyboard, join_channel_picker_keyboard,
    multi_vote_mode_keyboard,
)

logger = logging.getLogger("giveaway_wizard")


def _resolve_channel_id(giveaway_service: GiveawayService):
    """Legacy single-channel fallback — only used when no channel_service
    is wired at all (context.bot_data has no 'channel_service' key). In
    the real running bot, channel_service is always present (see
    main.py), so this path only exists to keep this module usable in
    isolation (e.g. tests that construct a bare bot_data)."""
    target = CONFIG.voting_channel
    if target.lstrip("-").isdigit():
        return int(target)
    return target


async def _reply(update: Update, text: str, reply_markup) -> None:
    """Sends the given text as a reply, regardless of whether this call
    came from the /creategiveaway command or the Create button."""
    if update.callback_query:
        await update.callback_query.answer()
        await update.callback_query.message.reply_text(text, parse_mode="HTML", reply_markup=reply_markup)
    else:
        await update.message.reply_text(text, parse_mode="HTML", reply_markup=reply_markup)


async def _finish_creation(update: Update, context: ContextTypes.DEFAULT_TYPE, user, channel_id, required_channels) -> None:
    """Start the campaign-details wizard after channel ownership is verified."""
    import time
    clear_awaiting_states(context.user_data)
    context.user_data.pop("gw_pending_create", None)
    context.user_data.pop("gw_pending_host_channel_id", None)
    context.user_data["gw_pending_create"] = {
        "host_id": int(user.id),
        "channel_id": channel_id,
        "required_channels": list(required_channels),
        "created_at": time.time(),
        "step": "title",
        "title": "",
        "description": "",
        "prize": "",
        "min_votes": 0,
        "max_winners": 1,
    }
    text = (
        f"{heading('🎁', 'NEW GIVEAWAY')}\n\n"
        "<b>Step 1 of 6 · Giveaway title</b>\n"
        "Send a clear title (3–80 characters). This appears on the giveaway card.\n\n"
        "Send <code>/cancel</code> anytime to stop setup."
    )
    await _reply(update, text, None)


def _duration_seconds(raw: str) -> int | None:
    """Parse a bounded duration such as 12h, 2d or 30d."""
    import re
    match = re.fullmatch(r"\s*(\d{1,3})\s*([hd])\s*", raw, re.IGNORECASE)
    if not match:
        return None
    amount = int(match.group(1))
    unit = match.group(2).lower()
    seconds = amount * (3600 if unit == "h" else 86400)
    return seconds if 3600 <= seconds <= 90 * 86400 else None


def _details_prompt(step: str) -> str:
    prompts = {
        "description": "<b>Step 2 of 6 · Description</b>\nSend a short description (up to 500 characters), or send <code>skip</code>.",
        "prize": "<b>Step 3 of 6 · Prize</b>\nWhat is the prize? (2–100 characters), or send <code>skip</code>.",
        "duration": "<b>Step 4 of 6 · Duration</b>\nWhen should the giveaway end? Send a duration such as <code>24h</code>, <code>7d</code> or <code>30d</code>. Minimum 1 hour; maximum 90 days.",
        "min_votes": "<b>Step 5 of 6 · Minimum votes</b>\nEnter the minimum votes required to qualify (0–100000). Send <code>0</code> if there is no minimum.",
        "max_winners": "<b>Step 6 of 6 · Number of winners</b>\nEnter how many winners can be selected (1–20).",
    }
    return f"{heading('✦', 'GIVEAWAY SETUP')}\n\n{prompts[step]}\n\nSend <code>/cancel</code> to cancel."


async def handle_giveaway_details_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Consume the host's private-chat campaign setup replies."""
    import time
    user = update.effective_user
    message = update.effective_message
    pending = context.user_data.get("gw_pending_create")
    if not pending:
        return False
    if not user or int(pending.get("host_id", -1)) != int(user.id):
        return False
    if getattr(update.effective_chat, "type", "private") != "private":
        return True
    if time.time() - float(pending.get("created_at", 0)) > 1800:
        context.user_data.pop("gw_pending_create", None)
        await message.reply_text("This giveaway setup expired. Please start again with Create Giveaway.")
        return True

    raw = (message.text or "").strip()
    value = raw
    step = pending.get("step")
    skip = raw.lower() in {"skip", "-", "none"}

    if step == "title":
        if not 3 <= len(value) <= 80:
            await message.reply_text("Title must be 3–80 characters. Please try again.")
            return True
        pending["title"] = value
        pending["step"] = "description"
    elif step == "description":
        if not skip and len(value) > 500:
            await message.reply_text("Description is too long. Keep it within 500 characters or send <code>skip</code>.", parse_mode="HTML")
            return True
        pending["description"] = "" if skip else value
        pending["step"] = "prize"
    elif step == "prize":
        if not skip and not 2 <= len(value) <= 100:
            await message.reply_text("Prize must be 2–100 characters, or send <code>skip</code>.", parse_mode="HTML")
            return True
        pending["prize"] = "" if skip else value
        pending["step"] = "duration"
    elif step == "duration":
        seconds = _duration_seconds(value)
        if seconds is None:
            await message.reply_text("Invalid duration. Use 1h–90d, for example <code>24h</code> or <code>7d</code>.", parse_mode="HTML")
            return True
        pending["end_time"] = time.time() + seconds
        pending["step"] = "min_votes"
    elif step == "min_votes":
        if not value.isdigit() or not 0 <= int(value) <= 100000:
            await message.reply_text("Enter a whole number from 0 to 100000.")
            return True
        pending["min_votes"] = int(value)
        pending["step"] = "max_winners"
    elif step == "max_winners":
        if not value.isdigit() or not 1 <= int(value) <= 20:
            await message.reply_text("Enter a whole number from 1 to 20.")
            return True
        pending["max_winners"] = int(value)
        pending["step"] = "voting"
        await message.reply_text(
            f"{heading('⚙️', 'VOTING RULE')}\n\n"
            "Choose the voting rule for this giveaway. Participants cannot change it.\n\n"
            "<b>Multi ON:</b> one vote per contestant per account.\n"
            "<b>Multi OFF:</b> one total vote per account.",
            parse_mode="HTML", reply_markup=multi_vote_mode_keyboard(),
        )
        return True
    else:
        return False

    await message.reply_text(_details_prompt(pending["step"]), parse_mode="HTML")
    return True


async def cancel_giveaway_setup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Cancel a pending giveaway setup without creating a record."""
    context.user_data.pop("gw_pending_create", None)
    context.user_data.pop("gw_pending_host_channel_id", None)
    if update.callback_query:
        await update.callback_query.answer("Giveaway setup cancelled.")
        await update.callback_query.message.reply_text("Giveaway setup cancelled. No giveaway was created.")
    elif update.effective_message:
        await update.effective_message.reply_text("Giveaway setup cancelled. No giveaway was created.")


async def multi_vote_setting_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Create a complete campaign after its host chooses the per-campaign vote mode."""
    import time
    query = update.callback_query
    _, args = decode(query.data)
    mode = args[0].lower() if args else ""
    pending = context.user_data.get("gw_pending_create")
    if mode not in {"on", "off"} or not pending or pending.get("step") != "voting":
        await query.answer("Setup is incomplete or expired. Please start again.", show_alert=True)
        return
    if int(pending.get("host_id", -1)) != int(update.effective_user.id):
        await query.answer("Only the host who started this setup can continue.", show_alert=True)
        return
    if time.time() - float(pending.get("created_at", 0)) > 1800:
        context.user_data.pop("gw_pending_create", None)
        await query.answer("Setup expired. Please start again.", show_alert=True)
        return

    context.user_data.pop("gw_pending_create", None)
    giveaway_service: GiveawayService = context.bot_data["giveaway_service"]
    user = update.effective_user
    multi_enabled = mode == "on"
    rec = await giveaway_service.create_giveaway(
        host_id=user.id,
        channel_id=pending["channel_id"],
        config={
            "title": pending["title"],
            "description": pending.get("description", ""),
            "prize": pending.get("prize", ""),
            "start_time": time.time(),
            "end_time": pending["end_time"],
            "min_votes": pending["min_votes"],
            "max_winners": pending["max_winners"],
            "required_channels": pending["required_channels"],
            "multi_vote_enabled": multi_enabled,
            "review_chat_id": user.id,
        },
    )
    community = context.bot_data.get("community_service")
    if community is not None:
        try:
            await community.claim_mission(user.id, "first_giveaway")
        except Exception:
            pass
    bot_username = context.bot.username
    creator_sync = context.bot_data.get("creator_sync")
    if creator_sync is not None:
        try:
            channel = None
            try:
                channel = await context.bot.get_chat(pending["channel_id"])
            except Exception:
                pass
            await creator_sync.enqueue_giveaway(rec, user, bot_username, channel=channel)
        except Exception:
            logger.warning("Creator projection queue unavailable; giveaway remains in bot storage")
    join_url = f"https://t.me/{bot_username}?start={rec.id}"
    mode_text = "ON · one vote per contestant" if multi_enabled else "OFF · one total vote per giveaway"
    text = (
        f"{heading('🎉', 'GIVEAWAY CREATED')}\n\n"
        f"<b>{esc(rec.data.get('title') or 'Giveaway')}</b> is ready.\n\n"
        f"<blockquote>🆔 ID · <code>{esc(rec.id)}</code>\n"
        f"🎁 Prize · {esc(rec.data.get('prize') or 'Not specified')}\n"
        f"⏳ Ends · <b>{esc(fmt_time(rec.data['end_time']))}</b>\n"
        f"🏆 Winners · <b>{int(rec.data['max_winners'])}</b>\n"
        f"🗳 Voting · <b>{mode_text}</b>\n"
        f"🔗 {join_url}</blockquote>\n\n"
        "Share the link with participants. Entry review and voting are handled in the bot."
    )
    await query.answer("Giveaway created.")
    await query.message.reply_text(text, parse_mode="HTML", reply_markup=share_giveaway_keyboard(join_url))


async def start_wizard(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Entry point for the Create button and /creategiveaway.

    Channel resolution (multi-channel CONNECT system, spec §5/§6):

    There is no default/fallback channel for real hosts, ever — every host,
    Premium or not, must connect a channel they themselves administer (and
    that the bot itself is an admin of) before a giveaway can be created
    there:
      - Host has zero connected channels -> ask them to connect one
        (the bot asks for the channel's details) before anything is
        created. Connecting requires BOTH: the requesting user is
        themselves an admin of that channel, AND the bot is an admin of
        it with posting/editing rights — checked live against Telegram,
        never assumed (see ChannelService). Either check failing means
        the channel is rejected and nothing is created.
      - Host has one or more connected channels -> ALWAYS shown a "pick a
        channel to host in" screen first (see host_channel_selected_
        callback below) — this is a deliberate tap every single time,
        even when there's only one channel or an active channel is
        already set, so a giveaway never lands somewhere the host didn't
        explicitly choose for THIS giveaway. Nothing is created yet at
        this point.

    Picking the host channel (host_channel_selected_callback) re-verifies
    ownership and live bot rights, then:
      - Non-Premium host -> proceeds to campaign details after choosing
        the hosting channel. required_channels is just that one channel.
      - Premium host with exactly one connected channel -> proceeds to
        campaign details after choosing it.
      - Premium host with more than one connected channel -> asked one
        more tap: keep the join-gate the same as the hosting channel, or
        require a different connected channel to join THIS giveaway
        (join_channel_selected_callback / join_channel_same_callback).
        This is the Premium-only "custom join-gate channel" permission —
        it's scoped to the one giveaway being created, never a global
        setting, so a host's other giveaways are unaffected.

    Once channel routing is verified, every host completes title, optional
    description/prize, duration, minimum-vote and winner-count fields, then
    chooses the voting mode for this giveaway.
    """
    giveaway_service: GiveawayService = context.bot_data["giveaway_service"]
    user = update.effective_user
    context.user_data.pop("gw_pending_create", None)
    context.user_data.pop("gw_pending_host_channel_id", None)
    channel_service = context.bot_data.get("channel_service")

    if channel_service is None:
        # Bare-bot_data test environments only — see docstring above.
        # Never reachable in the real running bot.
        channel_id = _resolve_channel_id(giveaway_service)
        await _finish_creation(update, context, user, channel_id, [CONFIG.required_channel])
        return

    owned = await channel_service.list_for_owner(user.id)

    if not owned:
        clear_awaiting_states(context.user_data)
        context.user_data["awaiting_channel_input"] = True
        await _reply(update, host_requires_channel_text(), add_channel_keyboard())
        return

    active = await channel_service.get_active_channel(user.id)
    active_id = active.id if active else None
    await _reply(update, host_pick_channel_text(), host_channel_picker_keyboard(owned, active_id))


async def host_channel_selected_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handles picking the hosting channel for THIS giveaway (gw_host_pick).
    Ownership and live bot rights are re-verified from the stored CHANNEL
    record itself, never trusted from the callback alone."""
    query = update.callback_query
    _, args = decode(query.data)
    if not args:
        await query.answer("Invalid selection.", show_alert=True)
        return
    channel_record_id = args[0]
    user = update.effective_user
    channel_service = context.bot_data["channel_service"]

    owned = await channel_service.get_owned(channel_record_id, user.id)
    if owned is None:
        await query.answer("❌ Access denied.", show_alert=True)
        return

    try:
        activated = await channel_service.set_active_channel(user.id, channel_record_id)
    except ChannelError as e:
        await _reply(update, channel_error_text(e.code, e.detail), channel_error_keyboard())
        return

    premium_service = context.bot_data.get("premium_service")
    is_premium = bool(premium_service) and await premium_service.is_active(user.id)

    all_owned = await channel_service.list_for_owner(user.id)
    others = [c for c in all_owned if c.id != channel_record_id]

    if is_premium and others:
        context.user_data["gw_pending_host_channel_id"] = channel_record_id
        await _reply(
            update,
            host_pick_join_channel_text(activated.data.get("title", "Untitled")),
            join_channel_picker_keyboard(others),
        )
        return

    await _finish_creation(update, context, user, activated.data["chat_id"], [activated.data["chat_id"]])


async def join_channel_same_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Premium join-gate step: keep the join-gate the same as the
    hosting channel just picked (gw_join_same)."""
    query = update.callback_query
    user = update.effective_user
    channel_record_id = context.user_data.pop("gw_pending_host_channel_id", None)
    channel_service = context.bot_data["channel_service"]

    owned = None if channel_record_id is None else await channel_service.get_owned(channel_record_id, user.id)
    if owned is None:
        await query.answer("Session expired — please tap Create again.", show_alert=True)
        return

    chat_id = owned.data["chat_id"]
    await _finish_creation(update, context, user, chat_id, [chat_id])


async def join_channel_selected_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Premium join-gate step: require a DIFFERENT connected channel to
    join THIS giveaway than the one it's hosted in (gw_join_pick). Both
    the hosting channel and the chosen join-gate channel are re-verified
    as owned by this host from their stored CHANNEL records — never
    trusted from user_data/callback_data alone."""
    query = update.callback_query
    _, args = decode(query.data)
    if not args:
        await query.answer("Invalid selection.", show_alert=True)
        return
    join_channel_record_id = args[0]
    user = update.effective_user
    channel_service = context.bot_data["channel_service"]

    host_channel_record_id = context.user_data.pop("gw_pending_host_channel_id", None)
    host_owned = None if host_channel_record_id is None else await channel_service.get_owned(host_channel_record_id, user.id)
    if host_owned is None:
        await query.answer("Session expired — please tap Create again.", show_alert=True)
        return

    join_owned = await channel_service.get_owned(join_channel_record_id, user.id)
    if join_owned is None:
        await query.answer("❌ Access denied.", show_alert=True)
        return

    await _finish_creation(update, context, user, host_owned.data["chat_id"], [join_owned.data["chat_id"]])

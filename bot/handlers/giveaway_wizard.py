"""
handlers/giveaway_wizard.py

Giveaway creation supports two paths:
- Full setup: the host enters the fields they care about and can skip
  description, prize, duration, minimum votes and winner count.
- Quick Link: creates a simple giveaway with safe defaults and no fixed
  end time; the host ends it manually from the giveaway dashboard.

Every path still requires an explicitly selected, host-owned channel.
Back/Skip/Cancel callbacks are tied to the active wizard step so stale
buttons cannot silently alter a later step.
"""
from __future__ import annotations

import logging
import re
import secrets
import time
import uuid

from telegram import Update
from telegram.ext import ContextTypes

from config import CONFIG
from services.giveaway_service import GiveawayService
from services.channel_service import ChannelError
from security.callbacks import decode
from utils.formatting import (
    heading, host_requires_channel_text, host_pick_channel_text,
    host_pick_join_channel_text, host_add_channel_prompt_text,
    channel_error_text, esc, fmt_time,
)
from utils.helpers import clear_awaiting_states
from utils.keyboards import (
    share_giveaway_keyboard, add_channel_keyboard, channel_error_keyboard,
    host_channel_picker_keyboard, host_channel_input_keyboard,
    join_channel_picker_keyboard,
    multi_vote_mode_keyboard, giveaway_setup_mode_keyboard,
    giveaway_step_keyboard, back_home, self_vote_mode_keyboard,
)

logger = logging.getLogger("giveaway_wizard")

_OPTIONAL_STEPS = {"description", "prize", "duration", "min_votes", "max_winners"}
_PREVIOUS_STEP = {
    "description": "title",
    "prize": "description",
    "duration": "prize",
    "min_votes": "duration",
    "max_winners": "min_votes",
    "voting": "max_winners",
    "self_voting": "voting",
}


def _channel_session_is_current(context: ContextTypes.DEFAULT_TYPE, session_key: str | None) -> bool:
    """Validate the channel picker token and its 30-minute lifetime."""
    created_at = float(context.user_data.get("gw_channel_session_created_at", 0) or 0)
    valid = bool(
        session_key
        and session_key == context.user_data.get("gw_channel_session")
        and created_at > 0
        and time.time() - created_at <= 1800
    )
    if not valid and session_key == context.user_data.get("gw_channel_session"):
        context.user_data.pop("gw_channel_session", None)
        context.user_data.pop("gw_channel_session_created_at", None)
        context.user_data.pop("gw_pending_host_channel_id", None)
        context.user_data.pop("awaiting_gw_host_channel_input", None)
    return valid


def _resolve_channel_id(giveaway_service: GiveawayService):
    """Legacy single-channel fallback for isolated tests only."""
    target = CONFIG.voting_channel
    if target.lstrip("-").isdigit():
        return int(target)
    return target

async def _is_premium_host(context: ContextTypes.DEFAULT_TYPE, user_id: int) -> bool:
    if int(user_id) == int(CONFIG.owner_id):
        return True
    premium_service = context.bot_data.get("premium_service")
    return bool(premium_service and await premium_service.is_active(user_id))


def _host_channel_limit(context: ContextTypes.DEFAULT_TYPE, is_premium: bool) -> int | None:
    """Free hosts connect one publication channel; Premium uses configured cap."""
    if not is_premium:
        return 1
    limit = int(CONFIG.premium_max_channels or 0)
    return limit if limit > 0 else None


async def _continue_after_host_channel(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    user,
    channel_record_id: str,
    session_key: str,
) -> None:
    """Re-verify both admins, then keep Force-Join separate from publication."""
    if not _channel_session_is_current(context, session_key):
        if update.callback_query:
            await update.callback_query.answer("This channel selection has expired. Start again.", show_alert=True)
        elif update.effective_message:
            await update.effective_message.reply_text("This channel selection has expired. Start again with Create Giveaway.")
        return

    channel_service = context.bot_data.get("channel_service")
    if channel_service is None:
        await _reply(update, "Channel connection is unavailable. Please contact the bot owner.", back_home())
        return
    try:
        activated = await channel_service.set_active_channel(user.id, channel_record_id)
    except ChannelError as exc:
        await _reply(update, channel_error_text(exc.code, exc.detail), channel_error_keyboard())
        return

    is_premium = await _is_premium_host(context, user.id)
    all_owned = await channel_service.list_for_owner(user.id)
    other_channels = [item for item in all_owned if item.id != channel_record_id]

    # Premium users may select a separate Force-Join destination. The
    # publication channel remains activated.data["chat_id"] in every case.
    if is_premium and other_channels:
        context.user_data["gw_pending_host_channel_id"] = channel_record_id
        await _reply(
            update,
            host_pick_join_channel_text(activated.data.get("title", "Untitled")),
            join_channel_picker_keyboard(other_channels, session_key),
        )
        return

    # Free hosts keep the bot's configured Force-Join requirement. It is
    # deliberately NOT substituted for the selected publication channel.
    await _finish_creation(
        update, context, user,
        activated.data["chat_id"], [CONFIG.required_channel],
        channel_record_id=channel_record_id,
    )




async def _reply(update: Update, text: str, reply_markup) -> None:
    """Reply from either a command or a callback query."""
    if update.callback_query:
        await update.callback_query.answer()
        await update.callback_query.message.reply_text(
            text, parse_mode="HTML", reply_markup=reply_markup
        )
    else:
        message = getattr(update, "effective_message", None) or getattr(update, "message", None)
        if message is None:
            raise RuntimeError("Giveaway setup requires a Telegram message or callback query.")
        await message.reply_text(text, parse_mode="HTML", reply_markup=reply_markup)


def _setup_mode_prompt() -> str:
    return (
        f"{heading('🎁', 'GIVEAWAY SETUP')}\n\n"
        "<b>Choose how you want to create this giveaway.</b>\n\n"
        "🧾 <b>Full Setup</b> — enter a title and choose the details you need. "
        "Optional fields can be skipped and revisited with Back.\n\n"
        "⚡ <b>Quick Link</b> — instantly creates a simple giveaway link with "
        "a generated title, no prize/description, one winner and no fixed end time. "
        "You can end it manually from Manage Giveaways."
    )


def _details_prompt(step: str) -> str:
    prompts = {
        "title": (
            "<b>Step 1 of 6 · Giveaway title</b>\n"
            "Send a clear title (3–80 characters). This is the only required text field."
        ),
        "description": (
            "<b>Step 2 of 6 · Description</b>\n"
            "Send a short description (up to 500 characters), or tap Skip."
        ),
        "prize": (
            "<b>Step 3 of 6 · Prize</b>\n"
            "What is the prize? (2–100 characters), or tap Skip."
        ),
        "duration": (
            "<b>Step 4 of 6 · Duration</b>\n"
            "Send a duration such as <code>24h</code>, <code>7d</code> or <code>30d</code> "
            "(minimum 1 hour; maximum 90 days).\n"
            "Tap Skip for no automatic end — you will end it manually from the dashboard."
        ),
        "min_votes": (
            "<b>Step 5 of 6 · Minimum votes</b>\n"
            "Enter the minimum votes required to qualify (0–100000), or tap Skip for 0."
        ),
        "max_winners": (
            "<b>Step 6 of 6 · Number of winners</b>\n"
            "Enter how many winners can be selected (1–20), or tap Skip for 1 winner."
        ),
    }
    return (
        f"{heading('✦', 'GIVEAWAY SETUP')}\n\n"
        f"{prompts[step]}\n\n"
        "You can go Back at any step. Send <code>/cancel</code> to cancel setup."
    )


def _voting_prompt() -> str:
    return (
        f"{heading('⚙️', 'VOTING RULE')}\n\n"
        "Choose how many contestants each Telegram account may vote for.\n\n"
        "<b>Multi ON:</b> one vote per contestant per account.\n"
        "<b>Multi OFF:</b> one vote total across this giveaway."
    )


def _self_voting_prompt() -> str:
    return (
        f"{heading('🗳', 'SELF VOTING')}\n\n"
        "May a contestant cast one vote for their own entry?\n\n"
        "This setting is separate from the multi-vote limit and applies only to this giveaway."
    )


async def _send_current_step(update: Update, pending: dict) -> None:
    """Display the current details step (or voting selector) with navigation."""
    step = pending.get("step")
    if step == "voting":
        text, markup = _voting_prompt(), multi_vote_mode_keyboard(pending["creation_key"])
    elif step == "self_voting":
        text, markup = _self_voting_prompt(), self_vote_mode_keyboard(pending["creation_key"])
    else:
        text, markup = _details_prompt(step), giveaway_step_keyboard(step, pending["creation_key"])
    if update.callback_query:
        await update.callback_query.answer()
        await update.callback_query.message.reply_text(
            text, parse_mode="HTML", reply_markup=markup
        )
    else:
        await update.effective_message.reply_text(
            text, parse_mode="HTML", reply_markup=markup
        )


async def _finish_creation(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    user,
    channel_id,
    required_channels,
    channel_record_id: str | None = None,
) -> None:
    """After channel checks, let the host choose full setup or quick link."""
    clear_awaiting_states(context.user_data)
    context.user_data.pop("gw_pending_create", None)
    context.user_data.pop("gw_pending_host_channel_id", None)
    context.user_data.pop("gw_channel_session", None)
    context.user_data.pop("gw_channel_session_created_at", None)
    context.user_data.pop("awaiting_gw_host_channel_input", None)
    creation_key = uuid.uuid4().hex
    context.user_data["gw_pending_create"] = {
        "host_id": int(user.id),
        "channel_id": channel_id,
        "channel_record_id": str(channel_record_id) if channel_record_id else None,
        "required_channels": list(required_channels),
        "created_at": time.time(),
        "creation_key": creation_key,
        "step": "setup_mode",
        "title": "",
        "description": "",
        "prize": "",
        "end_time": None,
        "min_votes": 0,
        "max_winners": 1,
    }
    await _reply(update, _setup_mode_prompt(), giveaway_setup_mode_keyboard(creation_key))


def _duration_seconds(raw: str) -> int | None:
    """Parse a bounded duration such as 12h, 2d or 30d."""
    match = re.fullmatch(r"\s*(\d{1,3})\s*([hd])\s*", raw, re.IGNORECASE)
    if not match:
        return None
    amount = int(match.group(1))
    unit = match.group(2).lower()
    seconds = amount * (3600 if unit == "h" else 86400)
    return seconds if 3600 <= seconds <= 90 * 86400 else None


def _skip_step(pending: dict) -> bool:
    """Apply a Skip action only to optional fields."""
    step = pending.get("step")
    if step not in _OPTIONAL_STEPS:
        return False
    if step == "description":
        pending["description"] = ""
        pending["step"] = "prize"
    elif step == "prize":
        pending["prize"] = ""
        pending["step"] = "duration"
    elif step == "duration":
        pending["end_time"] = None
        pending["step"] = "min_votes"
    elif step == "min_votes":
        pending["min_votes"] = 0
        pending["step"] = "max_winners"
    elif step == "max_winners":
        pending["max_winners"] = 1
        pending["step"] = "voting"
    return True


def _get_pending_for_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    expected_step: str | None,
    expected_token: str | None = None,
):
    """Validate host, private chat, active step, session and 30-minute TTL."""
    import time as _time

    query = update.callback_query
    user = update.effective_user
    pending = context.user_data.get("gw_pending_create")
    if query.message is None or query.message.chat.type != "private":
        return None, "Open the setup in the bot's private chat."
    if pending is None:
        return None, "This setup is no longer active. Start Create Giveaway again."
    if user is None or int(pending.get("host_id", -1)) != int(user.id):
        return None, "Only the host who started this setup can continue."
    if _time.time() - float(pending.get("created_at", 0)) > 1800:
        context.user_data.pop("gw_pending_create", None)
        context.user_data.pop("gw_pending_host_channel_id", None)
        return None, "Setup expired. Please start again."
    if not expected_token:
        return None, "Invalid setup button. Use the latest setup message."
    if pending.get("creation_key") != expected_token:
        return None, "That button belongs to an earlier giveaway setup."
    if expected_step is not None and pending.get("step") != expected_step:
        return None, "That button belongs to an earlier step. Use the latest setup message."
    return pending, None


async def giveaway_setup_mode_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Choose the guided flow or create a minimal, manually-ended giveaway."""
    query = update.callback_query
    _, args = decode(query.data)
    mode = (args[0] if args else "").lower()
    session_key = args[1] if len(args) > 1 else None
    pending, error = _get_pending_for_callback(update, context, "setup_mode", session_key)
    if pending is None:
        await query.answer(error or "Setup unavailable.", show_alert=True)
        return
    if mode == "full":
        pending["step"] = "title"
        await _send_current_step(update, pending)
        return
    if mode != "quick":
        await query.answer("Invalid setup option.", show_alert=True)
        return

    user = update.effective_user
    first_name = " ".join(str(getattr(user, "first_name", "") or "Host").split())
    first_name = re.sub(r"[\x00-\x1f\x7f]", "", first_name)[:64].strip() or "Host"
    pending.update({
        "title": f"{first_name}'s Giveaway",
        "description": "",
        "prize": "",
        "end_time": None,
        "min_votes": 0,
        "max_winners": 1,
        "allow_self_vote": True,
        "manual_mode": True,
        "creation_mode": "quick",
        "step": "voting",
    })
    # Even the one-tap Quick Link path must explicitly choose its voting rule.
    await _send_current_step(update, pending)


async def handle_giveaway_details_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Consume the host's private-chat campaign setup replies."""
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
        context.user_data.pop("gw_pending_host_channel_id", None)
        await message.reply_text("This giveaway setup expired. Please start again with Create Giveaway.")
        return True

    value = (message.text or "").strip()
    step = pending.get("step")
    skip = value.lower() in {"skip", "-", "none"}

    if step == "title":
        if skip or not 3 <= len(value) <= 80:
            await message.reply_text(
                "A title is required (3–80 characters). Use Back to return to setup options, or /cancel."
            )
            return True
        pending["title"] = value
        pending["step"] = "description"
    elif step == "description":
        if not skip and len(value) > 500:
            await message.reply_text(
                "Description is too long. Keep it within 500 characters or tap Skip.",
                parse_mode="HTML",
            )
            return True
        pending["description"] = "" if skip else value
        pending["step"] = "prize"
    elif step == "prize":
        if not skip and not 2 <= len(value) <= 100:
            await message.reply_text(
                "Prize must be 2–100 characters, or tap Skip.",
                parse_mode="HTML",
            )
            return True
        pending["prize"] = "" if skip else value
        pending["step"] = "duration"
    elif step == "duration":
        if skip:
            pending["end_time"] = None
        else:
            seconds = _duration_seconds(value)
            if seconds is None:
                await message.reply_text(
                    "Invalid duration. Use 1h–90d (for example 24h or 7d), or tap Skip for manual ending.",
                    parse_mode="HTML",
                )
                return True
            pending["end_time"] = time.time() + seconds
        pending["step"] = "min_votes"
    elif step == "min_votes":
        if skip:
            pending["min_votes"] = 0
        elif value.isdigit() and 0 <= int(value) <= 100000:
            pending["min_votes"] = int(value)
        else:
            await message.reply_text("Enter a whole number from 0 to 100000, or tap Skip for 0.")
            return True
        pending["step"] = "max_winners"
    elif step == "max_winners":
        if skip:
            pending["max_winners"] = 1
        elif value.isdigit() and 1 <= int(value) <= 20:
            pending["max_winners"] = int(value)
        else:
            await message.reply_text("Enter a whole number from 1 to 20, or tap Skip for 1 winner.")
            return True
        pending["step"] = "voting"
    else:
        return False

    await _send_current_step(update, pending)
    return True


async def giveaway_skip_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Skip only the optional field shown by the button that was tapped."""
    query = update.callback_query
    _, args = decode(query.data)
    expected_step = args[0] if args else None
    session_key = args[1] if len(args) > 1 else None
    pending, error = _get_pending_for_callback(update, context, expected_step, session_key)
    if pending is None:
        await query.answer(error or "Setup unavailable.", show_alert=True)
        return
    if not _skip_step(pending):
        await query.answer("This field cannot be skipped.", show_alert=True)
        return
    await _send_current_step(update, pending)


async def giveaway_back_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Move back one step without discarding any values already entered."""
    query = update.callback_query
    _, args = decode(query.data)
    expected_step = args[0] if args else None
    session_key = args[1] if len(args) > 1 else None
    pending, error = _get_pending_for_callback(update, context, expected_step, session_key)
    if pending is None:
        await query.answer(error or "Setup unavailable.", show_alert=True)
        return

    current = pending.get("step")
    if current == "setup_mode":
        channel_service = context.bot_data.get("channel_service")
        channel_record_id = pending.get("channel_record_id")
        if channel_service is None or not channel_record_id:
            await query.answer("The channel picker is unavailable in this session. Use Cancel to exit.", show_alert=True)
            return
        owned = await channel_service.get_owned(channel_record_id, update.effective_user.id)
        if owned is None:
            await query.answer("Channel access changed. Start setup again.", show_alert=True)
            context.user_data.pop("gw_pending_create", None)
            return
        channels = await channel_service.list_for_owner(update.effective_user.id)
        active = await channel_service.get_active_channel(update.effective_user.id)
        context.user_data.pop("gw_pending_create", None)
        channel_session = secrets.token_hex(6)
        context.user_data["gw_channel_session"] = channel_session
        context.user_data["gw_channel_session_created_at"] = time.time()
        await query.answer()
        await query.message.reply_text(
            host_pick_channel_text(),
            parse_mode="HTML",
            reply_markup=host_channel_picker_keyboard(channels, active.id if active else None, channel_session),
        )
        return

    if current == "voting" and pending.get("creation_mode") == "quick":
        pending["step"] = "setup_mode"
        await query.answer()
        await query.message.reply_text(
            _setup_mode_prompt(), parse_mode="HTML",
            reply_markup=giveaway_setup_mode_keyboard(pending["creation_key"]),
        )
        return

    if current == "title":
        pending["step"] = "setup_mode"
        await query.answer()
        await query.message.reply_text(
            _setup_mode_prompt(), parse_mode="HTML",
            reply_markup=giveaway_setup_mode_keyboard(pending["creation_key"]),
        )
        return

    previous = _PREVIOUS_STEP.get(current)
    if previous is None:
        await query.answer("You cannot go back from this step.", show_alert=True)
        return
    pending["step"] = previous
    await _send_current_step(update, pending)


async def giveaway_back_join_channel_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Return from Premium join-gate selection to the host-channel picker."""
    query = update.callback_query
    user = update.effective_user
    channel_record_id = context.user_data.get("gw_pending_host_channel_id")
    channel_service = context.bot_data.get("channel_service")
    if query.message is None or query.message.chat.type != "private" or user is None:
        await query.answer("Open this setup in your private chat.", show_alert=True)
        return
    _, args = decode(query.data)
    session_key = args[0] if args else None
    if (
        channel_service is None
        or not channel_record_id
        or not session_key
        or not _channel_session_is_current(context, session_key)
    ):
        await query.answer("This channel selection has expired. Start again.", show_alert=True)
        context.user_data.pop("gw_pending_host_channel_id", None)
        return
    owned = await channel_service.get_owned(channel_record_id, user.id)
    if owned is None:
        await query.answer("Channel access changed. Start again.", show_alert=True)
        context.user_data.pop("gw_pending_host_channel_id", None)
        return
    channels = await channel_service.list_for_owner(user.id)
    active = await channel_service.get_active_channel(user.id)
    await query.answer()
    await query.message.reply_text(
        host_pick_channel_text(),
        parse_mode="HTML",
        reply_markup=host_channel_picker_keyboard(channels, active.id if active else None, session_key),
    )


async def cancel_giveaway_setup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Cancel /cancel or a Cancel button, without creating a giveaway."""
    if update.callback_query:
        query = update.callback_query
        _, args = decode(query.data)
        expected_step = args[0] if args else None
        session_key = args[1] if len(args) > 1 else None
        pending = context.user_data.get("gw_pending_create")
        if expected_step and (
            pending is None
            or not session_key
            or pending.get("creation_key") != session_key
        ):
            await query.answer("That Cancel button belongs to an earlier setup.", show_alert=True)
            return
        if expected_step and pending and pending.get("step") != expected_step:
            await query.answer("That Cancel button belongs to an earlier step.", show_alert=True)
            return
        if pending and update.effective_user and int(pending.get("host_id", -1)) != int(update.effective_user.id):
            await query.answer("Only the host can cancel this setup.", show_alert=True)
            return
        context.user_data.pop("gw_pending_create", None)
        context.user_data.pop("gw_pending_host_channel_id", None)
        context.user_data.pop("gw_channel_session", None)
        context.user_data.pop("gw_channel_session_created_at", None)
        context.user_data.pop("awaiting_gw_host_channel_input", None)
        await query.answer("Giveaway setup cancelled.")
        await query.message.reply_text(
            "Giveaway setup cancelled. No giveaway was created.",
            reply_markup=back_home(),
        )
    elif update.effective_message:
        context.user_data.pop("gw_pending_create", None)
        context.user_data.pop("gw_pending_host_channel_id", None)
        context.user_data.pop("gw_channel_session", None)
        context.user_data.pop("gw_channel_session_created_at", None)
        context.user_data.pop("awaiting_gw_host_channel_input", None)
        await update.effective_message.reply_text(
            "Giveaway setup cancelled. No giveaway was created.",
            reply_markup=back_home(),
        )


async def _create_giveaway_from_pending(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    multi_vote_enabled: bool,
) -> None:
    """Create once per wizard token, then return a direct participant link."""
    query = update.callback_query
    pending = context.user_data.get("gw_pending_create")
    user = update.effective_user
    if (
        pending is None
        or user is None
        or int(pending.get("host_id", -1)) != int(user.id)
        or pending.get("step") != "creating"
        or time.time() - float(pending.get("created_at", 0)) > 1800
    ):
        await query.answer("Setup is incomplete or expired. Please start again.", show_alert=True)
        return

    channel_service = context.bot_data.get("channel_service")
    if channel_service is not None:
        channel_record_id = pending.get("channel_record_id")
        if not channel_record_id:
            context.user_data.pop("gw_pending_create", None)
            await query.answer("No verified hosting channel is attached to this setup. Start again.", show_alert=True)
            await query.message.reply_text("No giveaway was created. Select and verify a hosting channel first.")
            return
        try:
            # Telegram admin rights may change while the host fills in the
            # giveaway details. Recheck the host AND the bot at final create.
            verified_channel = await channel_service.set_active_channel(user.id, channel_record_id)
        except ChannelError as exc:
            context.user_data.pop("gw_pending_create", None)
            await query.answer("Channel admin permissions changed. No giveaway was created.", show_alert=True)
            await query.message.reply_text(
                channel_error_text(exc.code, exc.detail)
                + "\n\nPlease restore the required admin permissions, then start Create Giveaway again.",
                parse_mode="HTML",
                reply_markup=channel_error_keyboard(),
            )
            return
        pending["channel_id"] = verified_channel.data["chat_id"]

    giveaway_service: GiveawayService = context.bot_data["giveaway_service"]
    try:
        rec = await giveaway_service.create_giveaway(
            host_id=user.id,
            channel_id=pending["channel_id"],
            config={
                "title": pending["title"],
                "description": pending.get("description", ""),
                "prize": pending.get("prize", ""),
                "start_time": time.time(),
                "end_time": pending.get("end_time"),
                "min_votes": int(pending.get("min_votes", 0)),
                "max_winners": int(pending.get("max_winners", 1)),
                "required_channels": pending["required_channels"],
                "multi_vote_enabled": bool(multi_vote_enabled),
                "allow_self_vote": bool(pending.get("allow_self_vote", False)),
                "review_chat_id": user.id,
                "creation_key": pending["creation_key"],
            },
        )
    except Exception:
        # Keep the same creation key and filled-in values. A retry cannot
        # create a duplicate even when storage succeeded before an audit
        # or network-side operation failed.
        pending["step"] = "voting"
        logger.exception("Giveaway creation failed for host %s", user.id)
        await query.answer("Creation failed. Your setup is saved; tap the option again to retry.", show_alert=True)
        return

    context.user_data.pop("gw_pending_create", None)
    context.user_data.pop("gw_pending_host_channel_id", None)
    community = context.bot_data.get("community_service")
    if community is not None:
        try:
            await community.claim_mission(user.id, "first_giveaway")
        except Exception:
            pass

    bot_username = getattr(context.bot, "username", None) or ""
    if not bot_username:
        # The giveaway is already safely stored. A missing username is a
        # deployment/config problem, not a reason to delete the record.
        logger.error("Giveaway %s was created but bot username is unavailable", rec.id)
        await query.answer("Giveaway created, but its link is unavailable. Contact the bot owner.", show_alert=True)
        return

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
    end_time = rec.data.get("end_time")
    end_label = esc(fmt_time(end_time)) if end_time else "Manual · host ends from dashboard"
    mode_text = "ON · one vote per contestant" if multi_vote_enabled else "OFF · one total vote per giveaway"
    text = (
        f"{heading('🎉', 'GIVEAWAY CREATED')}\n\n"
        f"<b>{esc(rec.data.get('title') or 'Giveaway')}</b> is ready.\n\n"
        f"<blockquote>🆔 ID · <code>{esc(rec.id)}</code>\n"
        f"🎁 Prize · {esc(rec.data.get('prize') or 'Not specified')}\n"
        f"⏳ Ends · <b>{end_label}</b>\n"
        f"🏆 Winners · <b>{int(rec.data.get('max_winners', 1))}</b>\n"
        f"🗳 Voting · <b>{mode_text}</b>\n"
        f"🔗 {join_url}</blockquote>\n\n"
        "Share this link with participants. Entries and voting are handled by the bot.\n"
        + ("You can end this giveaway manually from Manage Giveaways." if not end_time else "")
    )
    await query.answer("Giveaway created.")
    await query.message.reply_text(
        text, parse_mode="HTML",
        reply_markup=share_giveaway_keyboard(join_url),
    )


async def multi_vote_setting_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Finish full setup after the host chooses the voting rule."""
    query = update.callback_query
    _, args = decode(query.data)
    mode = args[0].lower() if args else ""
    session_key = args[1] if len(args) > 1 else None
    pending, error = _get_pending_for_callback(update, context, "voting", session_key)
    if pending is None:
        await query.answer(error or "Setup unavailable.", show_alert=True)
        return
    if mode not in {"on", "off"}:
        await query.answer("Invalid voting mode.", show_alert=True)
        return
    pending["multi_vote_enabled"] = mode == "on"
    if pending.get("creation_mode") == "quick":
        pending["step"] = "creating"
        await _create_giveaway_from_pending(
            update, context, multi_vote_enabled=bool(pending["multi_vote_enabled"])
        )
        return
    pending["step"] = "self_voting"
    await _send_current_step(update, pending)


async def self_vote_setting_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Save the self-vote choice and finish Full Setup."""
    query = update.callback_query
    _, args = decode(query.data)
    mode = args[0].lower() if args else ""
    session_key = args[1] if len(args) > 1 else None
    pending, error = _get_pending_for_callback(update, context, "self_voting", session_key)
    if pending is None:
        await query.answer(error or "Setup unavailable.", show_alert=True)
        return
    if mode not in {"on", "off"}:
        await query.answer("Invalid self-voting option.", show_alert=True)
        return
    pending["allow_self_vote"] = mode == "on"
    pending["creation_mode"] = "full"
    pending["step"] = "creating"
    await _create_giveaway_from_pending(
        update, context,
        multi_vote_enabled=bool(pending.get("multi_vote_enabled", True)),
    )


async def start_wizard(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Every host chooses where this giveaway is published, independent of Force-Join."""
    giveaway_service: GiveawayService = context.bot_data["giveaway_service"]
    user = update.effective_user
    if user is None:
        return
    clear_awaiting_states(context.user_data)
    for key in (
        "gw_pending_create", "gw_pending_host_channel_id", "gw_channel_session",
        "gw_channel_session_created_at", "awaiting_gw_host_channel_input",
    ):
        context.user_data.pop(key, None)

    channel_service = context.bot_data.get("channel_service")
    if channel_service is None:
        # Compatibility fallback for isolated tests or legacy deployments
        # which deliberately do not install the per-host ChannelService.
        await _finish_creation(
            update, context, user, _resolve_channel_id(giveaway_service),
            [CONFIG.required_channel],
        )
        return

    owned = await channel_service.list_for_owner(user.id)
    active = await channel_service.get_active_channel(user.id)
    channel_session = secrets.token_hex(6)
    context.user_data["gw_channel_session"] = channel_session
    context.user_data["gw_channel_session_created_at"] = time.time()

    prompt = host_pick_channel_text() if owned else host_requires_channel_text()
    await _reply(
        update,
        prompt,
        host_channel_picker_keyboard(owned, active.id if active else None, channel_session),
    )


async def host_channel_add_start_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Open the channel-link input while preserving this Create Giveaway session."""
    query = update.callback_query
    _, args = decode(query.data)
    session_key = args[0] if args else None
    user = update.effective_user
    if (
        query.message is None
        or query.message.chat.type != "private"
        or user is None
        or not _channel_session_is_current(context, session_key)
    ):
        await query.answer("This channel selection has expired. Start Create Giveaway again.", show_alert=True)
        return

    channel_service = context.bot_data.get("channel_service")
    if channel_service is None:
        await query.answer("Channel connection is unavailable.", show_alert=True)
        return

    owned = await channel_service.list_for_owner(user.id)
    is_premium = await _is_premium_host(context, user.id)
    limit = _host_channel_limit(context, is_premium)
    if limit is not None and len(owned) >= limit:
        note = (
            "Your free account already has its one hosting channel connected. "
            "Select it from the list, or upgrade to Premium for more channels."
            if not is_premium
            else "You have reached your connected-channel limit. Select an existing channel or remove one first."
        )
        await query.answer(note, show_alert=True)
        return

    clear_awaiting_states(context.user_data)
    context.user_data["awaiting_gw_host_channel_input"] = session_key
    await query.answer()
    await query.message.reply_text(
        host_add_channel_prompt_text(),
        parse_mode="HTML",
        reply_markup=host_channel_input_keyboard(session_key),
    )


async def host_channel_add_back_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Return from channel-link input to the same host picker session."""
    query = update.callback_query
    _, args = decode(query.data)
    session_key = args[0] if args else None
    user = update.effective_user
    if (
        query.message is None
        or query.message.chat.type != "private"
        or user is None
        or not _channel_session_is_current(context, session_key)
    ):
        await query.answer("This channel selection has expired. Start again.", show_alert=True)
        return
    context.user_data.pop("awaiting_gw_host_channel_input", None)
    channel_service = context.bot_data["channel_service"]
    owned = await channel_service.list_for_owner(user.id)
    active = await channel_service.get_active_channel(user.id)
    await query.answer()
    await query.message.reply_text(
        host_pick_channel_text() if owned else host_requires_channel_text(),
        parse_mode="HTML",
        reply_markup=host_channel_picker_keyboard(owned, active.id if active else None, session_key),
    )


async def host_channel_add_cancel_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Cancel channel connection and the pending giveaway setup without creating anything."""
    query = update.callback_query
    _, args = decode(query.data)
    session_key = args[0] if args else None
    if not _channel_session_is_current(context, session_key):
        await query.answer("This setup has expired.", show_alert=True)
        return
    context.user_data.pop("awaiting_gw_host_channel_input", None)
    context.user_data.pop("gw_pending_host_channel_id", None)
    context.user_data.pop("gw_channel_session", None)
    context.user_data.pop("gw_channel_session_created_at", None)
    await query.answer("Setup cancelled.")
    await query.message.reply_text(
        "Giveaway setup cancelled. No giveaway was created.",
        reply_markup=back_home(),
    )


async def handle_giveaway_host_channel_input_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Connect a public channel username/link and return to the active Create Giveaway flow."""
    session_key = context.user_data.get("awaiting_gw_host_channel_input")
    if not session_key:
        return False

    user = update.effective_user
    message = update.effective_message
    if user is None or message is None:
        return True
    if not _channel_session_is_current(context, session_key):
        context.user_data.pop("awaiting_gw_host_channel_input", None)
        await message.reply_text("This channel selection expired. Start Create Giveaway again.")
        return True

    channel_service = context.bot_data.get("channel_service")
    if channel_service is None:
        context.user_data.pop("awaiting_gw_host_channel_input", None)
        await message.reply_text("Channel connection is unavailable. Please contact the bot owner.")
        return True

    is_premium = await _is_premium_host(context, user.id)
    owned = await channel_service.list_for_owner(user.id)
    limit = _host_channel_limit(context, is_premium)
    if limit is not None and len(owned) >= limit:
        context.user_data.pop("awaiting_gw_host_channel_input", None)
        await message.reply_text(
            "You have reached your connected hosting-channel limit. Select one of your existing channels.",
            reply_markup=host_channel_picker_keyboard(
                owned,
                (await channel_service.get_active_channel(user.id)).id
                if await channel_service.get_active_channel(user.id) else None,
                session_key,
            ),
        )
        return True

    raw = (message.text or "").strip()
    if not raw:
        await message.reply_text(
            "Send a channel @username, public t.me link, or numeric chat ID.",
            reply_markup=host_channel_input_keyboard(session_key),
        )
        return True

    anti_abuse = context.bot_data.get("anti_abuse")
    if anti_abuse is not None:
        from security.rate_limit import reject_if_limited
        if await reject_if_limited(
            update,
            anti_abuse.allow_channel_connect(user.id),
            message="Too many channel attempts. Please wait and try again.",
        ):
            return True

    try:
        channel = await channel_service.add_channel(user.id, raw)
    except ChannelError as exc:
        if exc.code == "already_connected_self":
            owned = await channel_service.list_for_owner(user.id)
            active = await channel_service.get_active_channel(user.id)
            await message.reply_text(
                "This channel is already connected. Select it from the channel list below.",
                reply_markup=host_channel_picker_keyboard(
                    owned, active.id if active else None, session_key
                ),
            )
            context.user_data.pop("awaiting_gw_host_channel_input", None)
            return True
        await message.reply_text(
            channel_error_text(exc.code, exc.detail),
            parse_mode="HTML",
            reply_markup=host_channel_input_keyboard(session_key),
        )
        return True

    context.user_data.pop("awaiting_gw_host_channel_input", None)
    community = context.bot_data.get("community_service")
    if community is not None:
        try:
            await community.claim_mission(user.id, "connect_channel")
        except Exception:
            pass
    creator_sync = context.bot_data.get("creator_sync")
    if creator_sync is not None:
        try:
            await creator_sync.enqueue_channel(user, channel, "connected")
        except Exception:
            logger.warning("Creator channel projection could not be queued")

    await message.reply_text(
        f"✅ <b>{esc(channel.data.get('title', 'Channel'))}</b> connected. Verifying access...",
        parse_mode="HTML",
    )
    await _continue_after_host_channel(update, context, user, channel.id, session_key)


async def host_channel_selected_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Select and re-verify this host's publication channel for this giveaway."""
    query = update.callback_query
    _, args = decode(query.data)
    if len(args) < 2:
        await query.answer("This channel selection is outdated. Tap Create again.", show_alert=True)
        return
    channel_record_id, session_key = args[0], args[1]
    user = update.effective_user
    if (
        query.message is None
        or query.message.chat.type != "private"
        or user is None
        or not _channel_session_is_current(context, session_key)
    ):
        await query.answer("This channel selection has expired. Tap Create again.", show_alert=True)
        return

    channel_service = context.bot_data["channel_service"]
    owned = await channel_service.get_owned(channel_record_id, user.id)
    if owned is None:
        await query.answer("❌ You must still be a channel admin to host here.", show_alert=True)
        return
    await _continue_after_host_channel(update, context, user, channel_record_id, session_key)


async def join_channel_default_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Use the bot's configured Force-Join destination, not the publication channel."""
    query = update.callback_query
    _, args = decode(query.data)
    session_key = args[0] if args else None
    user = update.effective_user
    channel_record_id = context.user_data.get("gw_pending_host_channel_id")
    if (
        query.message is None
        or query.message.chat.type != "private"
        or user is None
        or not _channel_session_is_current(context, session_key)
    ):
        await query.answer("This channel selection has expired. Start again.", show_alert=True)
        return
    if not await _is_premium_host(context, user.id):
        await query.answer("Premium access is required for a custom join-gate choice.", show_alert=True)
        return
    channel_service = context.bot_data["channel_service"]
    host_owned = None if not channel_record_id else await channel_service.get_owned(channel_record_id, user.id)
    if host_owned is None:
        await query.answer("Your hosting-channel access changed. Start again.", show_alert=True)
        return
    context.user_data.pop("gw_pending_host_channel_id", None)
    await _finish_creation(
        update, context, user, host_owned.data["chat_id"],
        [CONFIG.required_channel], channel_record_id=channel_record_id,
    )


async def join_channel_same_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Use the just-selected hosting channel as this giveaway's join gate."""
    query = update.callback_query
    user = update.effective_user
    _, args = decode(query.data)
    session_key = args[0] if args else None
    channel_record_id = context.user_data.get("gw_pending_host_channel_id")
    if (
        query.message is None
        or query.message.chat.type != "private"
        or user is None
        or not _channel_session_is_current(context, session_key)
    ):
        await query.answer("This channel selection has expired. Tap Create again.", show_alert=True)
        return
    is_premium = await _is_premium_host(context, user.id)
    if not is_premium:
        await query.answer("Premium expired. Restart giveaway setup to use the shared channel.", show_alert=True)
        return
    channel_service = context.bot_data["channel_service"]
    owned = None if channel_record_id is None else await channel_service.get_owned(channel_record_id, user.id)
    if owned is None:
        await query.answer("Session expired — please tap Create again.", show_alert=True)
        return
    context.user_data.pop("gw_pending_host_channel_id", None)
    chat_id = owned.data["chat_id"]
    await _finish_creation(
        update, context, user, chat_id, [chat_id],
        channel_record_id=channel_record_id,
    )


async def join_channel_selected_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Choose and re-verify a separate Premium join-gate channel."""
    query = update.callback_query
    _, args = decode(query.data)
    if len(args) < 2:
        await query.answer("This channel selection is outdated. Tap Create again.", show_alert=True)
        return
    join_channel_record_id, session_key = args[0], args[1]
    user = update.effective_user
    if (
        query.message is None
        or query.message.chat.type != "private"
        or user is None
        or not _channel_session_is_current(context, session_key)
    ):
        await query.answer("This channel selection has expired. Tap Create again.", show_alert=True)
        return
    premium_service = context.bot_data.get("premium_service")
    is_premium = (
        int(user.id) == int(CONFIG.owner_id)
        or bool(premium_service and await premium_service.is_active(user.id))
    )
    if not is_premium:
        await query.answer("Premium expired. Restart giveaway setup to use the shared channel.", show_alert=True)
        return
    channel_service = context.bot_data["channel_service"]
    host_channel_record_id = context.user_data.get("gw_pending_host_channel_id")
    host_owned = None if host_channel_record_id is None else await channel_service.get_owned(host_channel_record_id, user.id)
    if host_owned is None:
        await query.answer("Session expired — please tap Create again.", show_alert=True)
        return
    join_owned = await channel_service.get_owned(join_channel_record_id, user.id)
    if join_owned is None:
        await query.answer("❌ Access denied.", show_alert=True)
        return

    context.user_data.pop("gw_pending_host_channel_id", None)
    await _finish_creation(
        update, context, user,
        host_owned.data["chat_id"], [join_owned.data["chat_id"]],
        channel_record_id=host_channel_record_id,
    )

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
from telegram.error import BadRequest
from telegram.ext import ContextTypes

from config import CONFIG
from services.giveaway_service import (
    GiveawayService, ActiveGiveawayConflict, HostChannelOwnershipConflict,
)
from services.channel_service import ChannelError
from security.callbacks import decode
from utils.formatting import (
    heading, host_pick_channel_text, giveaway_host_channel_empty_text,
    giveaway_host_channel_input_text, host_pick_join_channel_text,
    channel_error_text, esc, fmt_time,
)
from utils.helpers import clear_awaiting_states
from utils.keyboards import (
    share_giveaway_keyboard, channel_error_keyboard,
    giveaway_host_channel_picker_keyboard, giveaway_host_channel_input_keyboard,
    join_channel_picker_keyboard, multi_vote_mode_keyboard,
    giveaway_setup_mode_keyboard, giveaway_step_keyboard, back_home,
    self_vote_mode_keyboard, giveaway_announcement_keyboard,
)

logger = logging.getLogger("giveaway_wizard")

async def _answer_callback_safely(query, text: str | None = None, show_alert: bool = False) -> bool:
    """Acknowledge a callback without failing the wizard when Telegram has expired it."""
    kwargs = {}
    if text is not None:
        kwargs["text"] = text
    if show_alert:
        kwargs["show_alert"] = True
    try:
        await query.answer(**kwargs)
        return True
    except BadRequest as exc:
        message = str(exc).casefold()
        if (
            "query is too old" in message
            or "response timeout expired" in message
            or "query id is invalid" in message
        ):
            logger.debug("Skipped an expired Telegram callback acknowledgement in the giveaway wizard.")
            return False
        raise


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
    return valid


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
        "Set the voting limit for each Telegram account in this giveaway.\n\n"
        "<b>Multi ON</b> — one vote for each contestant. An account may vote "
        "for A, B and C once each, but cannot vote for A twice.\n\n"
        "<b>Multi OFF</b> — one vote total, with one active vote at a time. An account may move its vote "
        "from A to B or C at any time; the previous entry's count is reduced automatically.\n\n"
        "This rule applies only to this giveaway. Self-voting is a separate setting."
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
    creation_key = uuid.uuid4().hex
    context.user_data["gw_pending_create"] = {
        "host_id": int(user.id),
        "channel_id": channel_id,
        "channel_record_id": str(channel_record_id) if channel_record_id else None,
        "hosting_channel_record_id": str(channel_record_id) if channel_record_id else None,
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
        host_channels = context.bot_data.get("giveaway_host_channel_service")
        channel_record_id = pending.get("hosting_channel_record_id") or pending.get("channel_record_id")
        if host_channels is None or not channel_record_id:
            await query.answer("The giveaway channel picker is unavailable. Use Cancel to exit.", show_alert=True)
            return
        owned = await host_channels.get_owned(channel_record_id, update.effective_user.id)
        if owned is None:
            await query.answer("Giveaway channel access changed. Start setup again.", show_alert=True)
            context.user_data.pop("gw_pending_create", None)
            return
        channels = await host_channels.list_for_owner(update.effective_user.id)
        context.user_data.pop("gw_pending_create", None)
        channel_session = secrets.token_hex(6)
        context.user_data["gw_channel_session"] = channel_session
        context.user_data["gw_channel_session_created_at"] = time.time()
        await query.answer()
        await query.message.reply_text(
            host_pick_channel_text(),
            parse_mode="HTML",
            reply_markup=giveaway_host_channel_picker_keyboard(channels, channel_session),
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
    host_channels = context.bot_data.get("giveaway_host_channel_service")
    if query.message is None or query.message.chat.type != "private" or user is None:
        await query.answer("Open this setup in your private chat.", show_alert=True)
        return
    _, args = decode(query.data)
    session_key = args[0] if args else None
    if (
        host_channels is None
        or not channel_record_id
        or not session_key
        or not _channel_session_is_current(context, session_key)
    ):
        await query.answer("This channel selection has expired. Start again.", show_alert=True)
        context.user_data.pop("gw_pending_host_channel_id", None)
        return
    owned = await host_channels.get_owned(channel_record_id, user.id)
    if owned is None:
        await query.answer("Giveaway channel access changed. Start again.", show_alert=True)
        context.user_data.pop("gw_pending_host_channel_id", None)
        return
    channels = await host_channels.list_for_owner(user.id)
    await query.answer()
    await query.message.reply_text(
        host_pick_channel_text(),
        parse_mode="HTML",
        reply_markup=giveaway_host_channel_picker_keyboard(channels, session_key),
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
        context.user_data.pop("awaiting_giveaway_host_channel_input", None)
        await query.answer("Giveaway setup cancelled.")
        await query.message.reply_text(
            "Giveaway setup cancelled. No giveaway was created.",
            reply_markup=back_home(),
        )
    elif update.effective_message:
        if (
            context.user_data.get("awaiting_complaint")
            and getattr(update.effective_chat, "type", None) == "private"
        ):
            context.user_data.pop("awaiting_complaint", None)
            await update.effective_message.reply_text("Complaint submission cancelled.")
            return
        context.user_data.pop("gw_pending_create", None)
        context.user_data.pop("gw_pending_host_channel_id", None)
        context.user_data.pop("gw_channel_session", None)
        context.user_data.pop("gw_channel_session_created_at", None)
        context.user_data.pop("awaiting_giveaway_host_channel_input", None)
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

    # Re-verify both the host and Bot immediately before persisting the
    # giveaway. If either lost admin/post/edit rights during a long setup,
    # abort rather than quietly publishing into a stale/default channel.
    host_channels = context.bot_data.get("giveaway_host_channel_service")
    hosting_record_id = pending.get("hosting_channel_record_id")
    if host_channels is None or not hosting_record_id:
        context.user_data.pop("gw_pending_create", None)
        await query.answer(
            "A verified giveaway channel is required. No giveaway was created.",
            show_alert=True,
        )
        if query.message is not None:
            await query.message.reply_text(
                "Connect a hosting channel where both you and the Bot are administrators, then start again.",
                reply_markup=back_home(),
            )
        return

    try:
        verified_channel = await host_channels.verify_for_host(hosting_record_id, user.id)
    except ChannelError as exc:
        context.user_data.pop("gw_pending_create", None)
        context.user_data.pop("gw_pending_host_channel_id", None)
        await query.answer(
            "Hosting-channel permissions changed. No giveaway was created.",
            show_alert=True,
        )
        if query.message is not None:
            await query.message.reply_text(
                "❌ <b>No giveaway was created.</b>\n\n"
                + channel_error_text(exc.code, exc.detail),
                parse_mode="HTML",
                reply_markup=channel_error_keyboard(),
            )
        return
    except Exception:
        logger.exception("Could not re-verify hosting channel before giveaway creation")
        context.user_data.pop("gw_pending_create", None)
        context.user_data.pop("gw_pending_host_channel_id", None)
        await query.answer(
            "The hosting channel could not be verified. No giveaway was created.",
            show_alert=True,
        )
        if query.message is not None:
            await query.message.reply_text(
                "Telegram could not verify the hosting channel just now. Please reconnect it and try again.",
                reply_markup=back_home(),
            )
        return

    try:
        verified_chat_id = int(verified_channel.data.get("chat_id"))
        pending_chat_id = int(pending.get("channel_id"))
    except (AttributeError, TypeError, ValueError):
        verified_chat_id = pending_chat_id = None
    if verified_chat_id is None or verified_chat_id != pending_chat_id:
        context.user_data.pop("gw_pending_create", None)
        await query.answer(
            "The selected hosting channel changed. No giveaway was created.",
            show_alert=True,
        )
        if query.message is not None:
            await query.message.reply_text(
                "Please choose and verify your giveaway hosting channel again.",
                reply_markup=back_home(),
            )
        return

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
                "hosting_channel_record_id": pending.get("hosting_channel_record_id"),
                "hosting_channel_owner_id": int(
                    verified_channel.data.get("owner_id") or user.id
                ),
                "creation_key": pending["creation_key"],
            },
        )
    except HostChannelOwnershipConflict:
        pending["step"] = "self_voting" if pending.get("creation_mode") == "full" else "voting"
        await query.answer(
            "This hosting channel belongs to a different host. No giveaway was created.",
            show_alert=True,
        )
        await query.message.reply_text(
            "❌ <b>HOSTING CHANNEL OWNERSHIP MISMATCH</b>\n\n"
            "Reconnect a channel that is linked to your own host account, then retry. "
            "No giveaway or vote data was changed.",
            parse_mode="HTML",
        )
        return
    except ActiveGiveawayConflict as exc:
        # Storage performs this check and insert under one lock, so two
        # near-simultaneous wizard submissions cannot both win.
        pending["step"] = "self_voting" if pending.get("creation_mode") == "full" else "voting"
        await query.answer("This channel already has an active giveaway.", show_alert=True)
        await query.message.reply_text(
            "⚠️ <b>CHANNEL ALREADY IN USE</b>\n\n"
            f"An active giveaway (<code>{esc(exc.giveaway_id)}</code>) already exists in this channel. "
            "End it from Manage Giveaways before creating another one. "
            "Your current setup is preserved; you can retry after the existing giveaway ends.",
            parse_mode="HTML",
        )
        return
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

    # Restore the historical public announcement in the selected hosting
    # channel. Claim the delivery before sending so a repeated callback or
    # a retry after a storage/audit error cannot post the same announcement
    # twice under normal operation.
    announcement_status = str(rec.data.get("announcement_status") or "pending").lower()
    if announcement_status == "pending":
        try:
            await giveaway_service.mark_announcement_sending(rec.id)
            announcement_lines = [
                f"{heading('🎉', 'NEW GIVEAWAY STARTED')}",
                f"<b>{esc(rec.data.get('title') or 'Giveaway')}</b>",
            ]
            description = str(rec.data.get("description") or "").strip()
            if description:
                announcement_lines.append(esc(description))
            announcement_lines.extend([
                f"🎁 Prize · <b>{esc(rec.data.get('prize') or 'Not specified')}</b>",
                f"🏆 Winners · <b>{int(rec.data.get('max_winners', 1))}</b>",
                f"⏳ Ends · <b>{esc(fmt_time(rec.data.get('end_time'))) if rec.data.get('end_time') else 'Manual · host ends from dashboard'}</b>",
                "",
                "Tap below to enter the giveaway.",
            ])
            announcement = await context.bot.send_message(
                chat_id=pending["channel_id"],
                text="\n\n".join(announcement_lines),
                parse_mode="HTML",
                reply_markup=giveaway_announcement_keyboard(join_url),
            )
            await giveaway_service.mark_announcement_sent(rec.id, announcement.message_id)
            announcement_status = "sent"
        except Exception as exc:
            logger.exception("Could not publish announcement for giveaway %s", rec.id)
            try:
                await giveaway_service.mark_announcement_failed(rec.id, type(exc).__name__)
            except Exception:
                logger.exception("Could not persist failed announcement status for giveaway %s", rec.id)
            announcement_status = "failed"
    elif announcement_status == "sending":
        # A prior process may have stopped between Telegram accepting the
        # post and persisting its message id. Do not blindly duplicate it.
        logger.warning("Giveaway %s has an uncertain in-flight announcement state", rec.id)

    end_time = rec.data.get("end_time")
    end_label = esc(fmt_time(end_time)) if end_time else "Manual · host ends from dashboard"
    mode_text = "ON · one vote per contestant" if multi_vote_enabled else "OFF · one switchable active vote"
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
        + (
            "\n\n✅ Announcement posted in the hosting channel."
            if announcement_status == "sent"
            else "\n\n⚠️ The giveaway was saved, but its channel announcement was not confirmed. Share the entry link above manually and check the hosting channel before reposting."
        )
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
    """Every host, free or Premium, chooses a distinct giveaway destination."""
    user = update.effective_user
    if user is None:
        return

    clear_awaiting_states(context.user_data)
    context.user_data.pop("gw_pending_create", None)
    context.user_data.pop("gw_pending_host_channel_id", None)
    context.user_data.pop("gw_channel_session", None)
    context.user_data.pop("gw_channel_session_created_at", None)
    context.user_data.pop("awaiting_giveaway_host_channel_input", None)

    host_channels = context.bot_data.get("giveaway_host_channel_service")
    if host_channels is None:
        # Never fall back to CONFIG.voting_channel/Force Join. A missing
        # hosting-channel service must stop creation before setup begins.
        logger.error(
            "Giveaway host-channel service is unavailable; refusing default-channel fallback."
        )
        await _reply(
            update,
            "⚠️ <b>GIVEAWAY CHANNEL SETUP UNAVAILABLE</b>\n\n"
            "No giveaway was created. Please contact the Bot Owner and try again later.",
            back_home(),
        )
        return

    channels = await host_channels.list_for_owner(user.id)
    session_key = secrets.token_hex(6)
    context.user_data["gw_channel_session"] = session_key
    context.user_data["gw_channel_session_created_at"] = time.time()

    if not channels:
        await _reply(
            update,
            giveaway_host_channel_empty_text(),
            giveaway_host_channel_picker_keyboard([], session_key),
        )
        return

    await _reply(
        update,
        host_pick_channel_text(),
        giveaway_host_channel_picker_keyboard(channels, session_key),
    )


async def start_giveaway_host_channel_input_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Ask the host for a public channel @username/link in the current wizard session."""
    query = update.callback_query
    _, args = decode(query.data)
    session_key = args[0] if args else None
    if (
        query.message is None
        or query.message.chat.type != "private"
        or update.effective_user is None
        or not _channel_session_is_current(context, session_key)
    ):
        await _answer_callback_safely(
            query, "This channel setup has expired. Tap Create Giveaway again.", show_alert=True
        )
        return

    clear_awaiting_states(context.user_data)
    context.user_data["awaiting_giveaway_host_channel_input"] = True
    await _answer_callback_safely(query)
    await query.message.reply_text(
        giveaway_host_channel_input_text(),
        parse_mode="HTML",
        reply_markup=giveaway_host_channel_input_keyboard(session_key),
    )


async def cancel_giveaway_host_channel_input_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Return to the current giveaway destination picker without touching Force Join."""
    query = update.callback_query
    _, args = decode(query.data)
    session_key = args[0] if args else None
    if (
        query.message is None
        or query.message.chat.type != "private"
        or update.effective_user is None
        or not _channel_session_is_current(context, session_key)
    ):
        await _answer_callback_safely(
            query, "This channel setup has expired. Tap Create Giveaway again.", show_alert=True
        )
        return

    context.user_data.pop("awaiting_giveaway_host_channel_input", None)
    # Acknowledge before the channel lookup so Telegram's callback deadline
    # is not consumed by storage/network work. Expired acknowledgements are
    # harmless: the picker can still be sent as a normal chat message.
    await _answer_callback_safely(query)
    host_channels = context.bot_data.get("giveaway_host_channel_service")
    channels = await host_channels.list_for_owner(update.effective_user.id)
    await query.message.reply_text(
        host_pick_channel_text() if channels else giveaway_host_channel_empty_text(),
        parse_mode="HTML",
        reply_markup=giveaway_host_channel_picker_keyboard(channels, session_key),
    )


async def handle_giveaway_host_channel_input_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Connect a target channel in a separate record namespace from Force Join."""
    if not context.user_data.get("awaiting_giveaway_host_channel_input"):
        return False
    user = update.effective_user
    message = update.effective_message
    if user is None or message is None or getattr(update.effective_chat, "type", "") != "private":
        return True

    session_key = context.user_data.get("gw_channel_session")
    if not _channel_session_is_current(context, session_key):
        context.user_data.pop("awaiting_giveaway_host_channel_input", None)
        await message.reply_text("This channel setup expired. Start Create Giveaway again.")
        return True

    raw = (message.text or "").strip()
    host_channels = context.bot_data.get("giveaway_host_channel_service")
    if host_channels is None:
        context.user_data.pop("awaiting_giveaway_host_channel_input", None)
        await message.reply_text("Giveaway channel setup is unavailable. Please try again later.")
        return True

    anti_abuse = context.bot_data.get("anti_abuse")
    if anti_abuse is not None and not anti_abuse.allow_channel_connect(user.id):
        await message.reply_text("Too many channel attempts. Please wait and try again.")
        return True

    try:
        rec = await host_channels.add_channel(user.id, raw)
    except ChannelError as exc:
        logger.info("Giveaway hosting channel connection failed for user %s (%s)", user.id, exc.code)
        await message.reply_text(
            channel_error_text(exc.code, exc.detail),
            parse_mode="HTML",
            reply_markup=giveaway_host_channel_input_keyboard(session_key),
        )
        return True
    except Exception:
        logger.exception("Unexpected giveaway hosting channel connection error for user %s", user.id)
        await message.reply_text(
            "Could not verify that channel right now. Check the link and bot permissions, then try again.",
            reply_markup=giveaway_host_channel_input_keyboard(session_key),
        )
        return True

    context.user_data.pop("awaiting_giveaway_host_channel_input", None)
    channels = await host_channels.list_for_owner(user.id)
    await message.reply_text(
        f"✅ <b>{esc(rec.data.get('title', 'Channel'))}</b> connected for giveaway hosting. "
        "Choose it below. Force Join settings were not changed.",
        parse_mode="HTML",
        reply_markup=giveaway_host_channel_picker_keyboard(channels, session_key),
    )
    return True


async def host_channel_selected_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Select a host channel, then independently choose a Force Join rule if configured."""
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

    host_channels = context.bot_data.get("giveaway_host_channel_service")
    if host_channels is None:
        await query.answer("Giveaway channel setup is unavailable. Try again later.", show_alert=True)
        return
    try:
        selected = await host_channels.verify_for_host(channel_record_id, user.id)
    except ChannelError as exc:
        await _reply(update, channel_error_text(exc.code, exc.detail), channel_error_keyboard())
        return

    premium_service = context.bot_data.get("premium_service")
    is_premium = (
        int(user.id) == int(CONFIG.owner_id)
        or bool(premium_service and await premium_service.is_active(user.id))
    )
    force_join_service = context.bot_data.get("channel_service")
    force_join_channels = (
        await force_join_service.list_for_owner(user.id)
        if is_premium and force_join_service is not None else []
    )

    if force_join_channels:
        context.user_data["gw_pending_host_channel_id"] = channel_record_id
        await _reply(
            update,
            host_pick_join_channel_text(selected.data.get("title", "Untitled")),
            join_channel_picker_keyboard(force_join_channels, session_key),
        )
        return

    await _finish_creation(
        update, context, user, selected.data["chat_id"],
        [CONFIG.required_channel], channel_record_id=channel_record_id,
    )


async def join_channel_same_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Use the bot's configured Force Join channel, never the hosting destination."""
    query = update.callback_query
    user = update.effective_user
    _, args = decode(query.data)
    session_key = args[0] if args else None
    host_record_id = context.user_data.get("gw_pending_host_channel_id")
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
        await query.answer("Premium expired. Restart giveaway setup.", show_alert=True)
        return

    host_channels = context.bot_data.get("giveaway_host_channel_service")
    host_owned = None if host_channels is None or host_record_id is None else await host_channels.get_owned(host_record_id, user.id)
    if host_owned is None:
        await query.answer("Session expired — please tap Create again.", show_alert=True)
        return
    try:
        host_owned = await host_channels.verify_for_host(host_record_id, user.id)
    except ChannelError as exc:
        await _reply(update, channel_error_text(exc.code, exc.detail), channel_error_keyboard())
        return

    context.user_data.pop("gw_pending_host_channel_id", None)
    await _finish_creation(
        update, context, user, host_owned.data["chat_id"],
        [CONFIG.required_channel], channel_record_id=host_record_id,
    )


async def join_channel_selected_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Select a separately connected Premium Force Join channel."""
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
        await query.answer("Premium expired. Restart giveaway setup.", show_alert=True)
        return

    host_channels = context.bot_data.get("giveaway_host_channel_service")
    host_record_id = context.user_data.get("gw_pending_host_channel_id")
    host_owned = None if host_channels is None or host_record_id is None else await host_channels.get_owned(host_record_id, user.id)
    if host_owned is None:
        await query.answer("Session expired — please tap Create again.", show_alert=True)
        return
    force_join_service = context.bot_data["channel_service"]
    join_owned = await force_join_service.get_owned(join_channel_record_id, user.id)
    if join_owned is None:
        await query.answer("❌ Access denied.", show_alert=True)
        return
    try:
        host_owned = await host_channels.verify_for_host(host_record_id, user.id)
    except ChannelError as exc:
        await _reply(update, channel_error_text(exc.code, exc.detail), channel_error_keyboard())
        return

    context.user_data.pop("gw_pending_host_channel_id", None)
    await _finish_creation(
        update, context, user,
        host_owned.data["chat_id"], [join_owned.data["chat_id"]],
        channel_record_id=host_record_id,
    )

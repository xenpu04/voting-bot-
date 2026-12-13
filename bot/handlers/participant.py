"""
handlers/participant.py
Participant entry flow: open a giveaway link (or /join <id>) -> bot asks
for a name -> the next text message from that user is treated as their
name and run through the moderation pipeline.

Participant state is status-aware: PENDING/APPROVED block re-entry;
REJECTED entries receive a neutral explanation and a real "Submit Again"
action. Flagged display-name text is never repeated in bot messages.

NEW: an auto-approved entry is now published to the voting channel as a
contestant immediately (see services/contestant_service.py) — previously
an approval only updated the database and DMed the participant; the
contestant stayed invisible inside the bot with no way for anyone to vote
for them.
"""
from __future__ import annotations
from telegram.error import TelegramError
from telegram import Update
from telegram.ext import ContextTypes
from config import CONFIG
from security.callbacks import decode
from services.giveaway_service import GiveawayService
from services.participant_service import ParticipantService
from services.contestant_service import ContestantService
from services.membership_service import MembershipService
from services.anti_abuse import AntiAbuseService
from security.validation import validate_display_name
from security.rate_limit import reject_if_limited
from utils.helpers import clear_awaiting_states
from utils.formatting import participant_card, esc, heading, giveaway_membership_gate_text
from utils.keyboards import review_buttons, resubmit_keyboard, giveaway_membership_gate_keyboard

_STATUS_LABEL = {
    "approved": "✅ Auto-approved",
    "rejected": "❌ Auto-rejected",
    "severe_rejected": "🚨 Severe name rejected (owner notified)",
    "pending_review": "🛡 Needs review (AI uncertain)",
}


async def _join_url_for_channel(bot, ref) -> str | None:
    ref = str(ref)
    if ref.startswith("@"):
        return f"https://t.me/{ref.lstrip('@')}"
    try:
        chat = await bot.get_chat(ref)
        if chat.username:
            return f"https://t.me/{chat.username}"
        if chat.invite_link:
            return chat.invite_link
        return await bot.export_chat_invite_link(chat_id=ref)
    except TelegramError:
        return None


async def _check_required_channels(update: Update, context: ContextTypes.DEFAULT_TYPE, giveaway, message) -> bool:
    required = giveaway.data.get("required_channels") or [CONFIG.required_channel]
    membership_service: MembershipService = context.bot_data["membership_service"]
    status, details = await membership_service.check_membership_of_all(update.effective_user.id, required)
    if status == "member":
        return True

    targets = []
    if status == "not_member":
        targets = [(str(ref), await _join_url_for_channel(context.bot, ref)) for ref in details]
        gate_text = giveaway_membership_gate_text()
    else:
        gate_text = (
            "Telegram could not verify your required channel membership right now. "
            "Your entry has not been submitted. Please retry shortly."
        )
    await message.reply_text(
        gate_text,
        parse_mode="HTML",
        reply_markup=giveaway_membership_gate_keyboard(giveaway.id, targets),
    )
    return False


async def check_giveaway_membership_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """✅ Check Membership button on the per-giveaway join gate."""
    query = update.callback_query
    _, args = decode(query.data)
    if not args:
        await query.answer("Invalid selection.", show_alert=True)
        return
    giveaway_id = args[0]
    giveaway_service: GiveawayService = context.bot_data["giveaway_service"]
    giveaway = await giveaway_service.get(giveaway_id)
    if giveaway is None or giveaway.data.get("state") != "ACTIVE":
        await query.answer("❌ That giveaway doesn't exist or has ended.", show_alert=True)
        return

    required = giveaway.data.get("required_channels") or [CONFIG.required_channel]
    membership_service: MembershipService = context.bot_data["membership_service"]
    status, details = await membership_service.check_membership_of_all(update.effective_user.id, required)
    if status != "member":
        unknown = status == "unknown"
        await query.answer(
            "Telegram could not verify membership. Please retry." if unknown else "❌ Still missing one or more channels.",
            show_alert=True,
        )
        if unknown:
            await query.message.reply_text(
                "Membership verification is temporarily unavailable. Your entry has not been submitted. Please try again."
            )
        return

    await query.answer("✅ Membership verified.")
    context.args = [giveaway_id]
    await join_cmd(update, context, message=query.message)


async def join_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE, message=None):
    """message override is used when invoked from callback membership verification."""
    message = message or update.message
    giveaway_service: GiveawayService = context.bot_data["giveaway_service"]
    participant_service: ParticipantService = context.bot_data["participant_service"]
    args = context.args
    if not args:
        await message.reply_text("Usage: /join <giveaway_id> — or open a giveaway's link directly.")
        return
    if str(args[0]).startswith("vote_"):
        from handlers.voting import begin_vote_flow
        participant_id = str(args[0])[5:]
        await begin_vote_flow(update, context, participant_id, message=message)
        return
    giveaway_id = args[0]
    giveaway = await giveaway_service.get(giveaway_id)
    if giveaway is None or giveaway.data.get("state") != "ACTIVE":
        await message.reply_text("❌ That giveaway doesn't exist or has ended.")
        return

    if not await _check_required_channels(update, context, giveaway, message):
        return

    active = await participant_service.get_active_entry(giveaway_id, update.effective_user.id)
    if active is not None:
        status_word = "pending review" if active.status == "pending_review" else "approved"
        await message.reply_text(f"ℹ️ You've already entered this giveaway ({status_word}).")
        return

    latest = await participant_service.latest_entry(giveaway_id, update.effective_user.id)
    if latest is not None and latest.status == "rejected":
        await message.reply_text(
            f"{heading('❌', 'ENTRY REJECTED')}\\n\\n"
            f"Your entry was not approved.\\n\\n"
            "You are not eligible with this name. Please try another name.",
            parse_mode="HTML",
            reply_markup=resubmit_keyboard(giveaway_id),
        )
        return

    clear_awaiting_states(context.user_data)
    context.user_data["awaiting_name_for"] = giveaway_id
    await message.reply_text(
        f"🎁 <b>{esc(giveaway.data.get('title'))}</b>\\n\\n"
        f"Please send the display name you want to use for this giveaway.",
        parse_mode="HTML",
    )


async def resubmit_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """The 'Submit Again' button on a rejection message."""
    query = update.callback_query
    _, args = decode(query.data)
    giveaway_id = args[0]

    giveaway_service: GiveawayService = context.bot_data["giveaway_service"]
    participant_service: ParticipantService = context.bot_data["participant_service"]
    giveaway = await giveaway_service.get(giveaway_id)
    if giveaway is None or giveaway.data.get("state") != "ACTIVE":
        await query.answer("❌ That giveaway doesn't exist or has ended.", show_alert=True)
        return

    active = await participant_service.get_active_entry(giveaway_id, update.effective_user.id)
    if active is not None:
        await query.answer("You already have a live entry for this giveaway.", show_alert=True)
        return

    clear_awaiting_states(context.user_data)
    context.user_data["awaiting_name_for"] = giveaway_id
    await query.answer()
    await query.message.reply_text(
        f"🎁 <b>{esc(giveaway.data.get('title'))}</b>\\n\\n"
        f"Please send the display name you want to use for this giveaway.",
        parse_mode="HTML",
    )


async def handle_free_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Generic text router — currently only handles the 'awaiting name' state."""
    giveaway_id = context.user_data.get("awaiting_name_for")
    if not giveaway_id:
        return

    anti_abuse: AntiAbuseService = context.bot_data["anti_abuse"]
    if await reject_if_limited(update, anti_abuse.allow_registration(update.effective_user.id)):
        return

    name = update.message.text.strip()
    ok, err = validate_display_name(name)
    if not ok:
        await update.message.reply_text(f"❌ {err} Try again.")
        return

    participant_service: ParticipantService = context.bot_data["participant_service"]
    giveaway_service: GiveawayService = context.bot_data["giveaway_service"]
    ack = await update.message.reply_text("⏳ Checking your entry…")
    rec, status = await participant_service.register(giveaway_id, update.effective_user.id, name)
    context.user_data.pop("awaiting_name_for", None)
    try:
        await ack.delete()
    except Exception:
        pass

    if status == "already_registered":
        await update.message.reply_text("ℹ️ You've already entered this giveaway.")
        return

    giveaway = await giveaway_service.get(giveaway_id)
    creator_sync = context.bot_data.get("creator_sync")
    if creator_sync is not None and rec is not None:
        try:
            await creator_sync.enqueue_participant(giveaway_id, rec, update.effective_user, status)
        except Exception:
            pass

    if status == "severe_rejected":
        await update.message.reply_text(
            "❌ You are not eligible with this name. Please try another name.",
            reply_markup=resubmit_keyboard(giveaway_id),
        )
        if giveaway is not None:
            notifier = context.bot_data.get("moderation_event_notifier")
            if notifier is not None:
                await notifier.notify_name_rejection(
                    user=update.effective_user,
                    giveaway_id=giveaway_id,
                    giveaway_title=giveaway.data.get("title", "Giveaway"),
                    category=rec.data.get("moderation_category") or "High-risk prohibited-activity category",
                    submitted_name=name,
                    severity="SEVERE",
                )
    elif status == "approved":
        await update.message.reply_text(
            "✅ You're in! Your entry has been approved.\\n\\n" + participant_card(name, update.effective_user.id, 0),
            parse_mode="HTML",
        )
        contestant_service: ContestantService = context.bot_data["contestant_service"]
        await contestant_service.publish_if_needed(context.bot, giveaway_id, rec.id)
    elif status == "rejected":
        await update.message.reply_text(
            "❌ You are not eligible with this name. Please try another name.",
            reply_markup=resubmit_keyboard(giveaway_id),
        )
        if giveaway is not None:
            notifier = context.bot_data.get("moderation_event_notifier")
            if notifier is not None:
                await notifier.notify_name_rejection(
                    user=update.effective_user,
                    giveaway_id=giveaway_id,
                    giveaway_title=giveaway.data.get("title", "Giveaway"),
                    category=rec.data.get("moderation_reason") or "Abusive or disallowed display-name category",
                    submitted_name=name,
                    severity="NAME REJECTED",
                )
    else:
        await update.message.reply_text(
            "🛡 Your entry needs a quick manual review. You'll be notified once it's approved."
        )
        if giveaway is not None:
            notifier = context.bot_data.get("moderation_event_notifier")
            if notifier is not None:
                await notifier.notify_name_manual_review(
                    user=update.effective_user,
                    giveaway_id=giveaway_id,
                    giveaway_title=giveaway.data.get("title", "Giveaway"),
                    submitted_name=name,
                    category="Ambiguous or low-confidence display-name category",
                )

    review_chat_id = giveaway.data.get("review_chat_id") if giveaway else None
    if review_chat_id:
        telegram_id = int(update.effective_user.id)
        owner_private_destination = int(review_chat_id) == int(CONFIG.owner_id)
        if owner_private_destination:
            display_name = esc(name)
            identity_line = (
                f'🆔 User ID : <code>{telegram_id}</code>\n'
                f'🔗 <a href="tg://user?id={telegram_id}">View Profile</a>'
            )
        else:
            display_name = "Hidden · Main Owner only"
            identity_line = f"🔐 Account reference : <code>••••{str(abs(telegram_id))[-4:].zfill(4)}</code>"
        await context.bot.send_message(
            chat_id=review_chat_id,
            text=(
                f"🛡 <b>PARTICIPANT REVIEW</b>\\n\\n"
                f"👤 <b>Participant:</b> {display_name}\\n"
                f"{identity_line}\\n\\n"
                f"🎁 <b>Giveaway:</b> {esc(giveaway.data.get('title'))}\\n"
                f"🤖 <b>Moderation:</b> {_STATUS_LABEL.get(status, status)}\\n"
                f"📝 <b>Reason:</b> {('Name did not meet the bot naming rules.' if status in {'rejected', 'severe_rejected'} else 'Additional safety review required.' if status == 'pending_review' else 'Automated checks passed.')}"
            ),
            parse_mode="HTML",
            reply_markup=None if status == "severe_rejected" else review_buttons(rec.id),
        )

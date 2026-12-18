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
import logging
import time
from telegram.error import BadRequest, TelegramError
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

logger = logging.getLogger("participant_handler")



async def _join_url_for_channel(bot, ref) -> str | None:
    """Best-effort invite link for a required-channel reference — either
    a public '@username' (trivial) or a private numeric chat_id, for
    which we ask Telegram for (or generate) an invite link. The bot is
    guaranteed to be an admin of any channel a host connected themselves
    (verified at connect time in services/channel_service.py), so this
    should virtually always succeed for those; the bot's own default
    channel is expected to be public. Never raises — a failed lookup
    just means no join button is shown for that one channel."""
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
    """Per-giveaway join gate (spec: required_channels — a Premium host's
    own connected channel(s), or the bot's default channel for everyone
    else). Real, live Telegram verification every time, exactly like the
    bot-wide /start gate — never assumes a prior pass still holds.
    Returns True if the user may proceed, False if a gate screen was
    shown instead (caller must stop)."""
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
    try:
        await query.answer("Checking channel membership…")
    except BadRequest:
        pass
    giveaway_service: GiveawayService = context.bot_data["giveaway_service"]
    giveaway = await giveaway_service.get(giveaway_id)
    if giveaway is None or giveaway.data.get("state") != "ACTIVE":
        if query.message is not None and callable(getattr(query.message, "reply_text", None)):
            await query.message.reply_text("That giveaway does not exist or has ended.")
        return

    required = giveaway.data.get("required_channels") or [CONFIG.required_channel]
    membership_service: MembershipService = context.bot_data["membership_service"]
    status, details = await membership_service.check_membership_of_all(update.effective_user.id, required)
    if status != "member":
        unknown = status == "unknown"
        if query.message is not None and callable(getattr(query.message, "reply_text", None)):
            await query.message.reply_text(
                "Telegram could not verify membership. Your entry has not been submitted; please retry."
                if unknown else "Please join the required channel(s), then tap Check Membership again."
            )
        return

    context.args = [giveaway_id]
    await join_cmd(update, context, message=query.message)


async def join_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE, message=None):
    """message: override for the message to reply on — used when this is
    invoked from a callback (post-membership-check) rather than a real
    /start or /join text command."""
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

    # State-aware: don't even ask for a name if this user already has a
    # live (pending/approved) entry, and show the CORRECT message if their
    # last entry was rejected instead of a generic "already joined".
    active = await participant_service.get_active_entry(giveaway_id, update.effective_user.id)
    if active is not None:
        status_word = "pending review" if active.status == "pending_review" else "approved"
        await message.reply_text(f"ℹ️ You've already entered this giveaway ({status_word}).")
        return

    latest = await participant_service.latest_entry(giveaway_id, update.effective_user.id)
    if latest is not None and latest.status == "rejected":
        await message.reply_text(
            f"{heading('❌', 'ENTRY REJECTED')}\n\n"
            f"Your entry was not approved.\n\n"
            "You are not eligible with this name. Please try another name.",
            parse_mode="HTML",
            reply_markup=resubmit_keyboard(giveaway_id),
        )
        return

    clear_awaiting_states(context.user_data)
    context.user_data["awaiting_name_for"] = giveaway_id
    await message.reply_text(
        f"🎁 <b>{esc(giveaway.data.get('title'))}</b>\n\n"
        f"Please send the display name you want to use for this giveaway.",
        parse_mode="HTML",
    )


async def resubmit_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """The 'Submit Again' button on a rejection message."""
    from security.callbacks import decode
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
        f"🎁 <b>{esc(giveaway.data.get('title'))}</b>\n\n"
        f"Please send the display name you want to use for this giveaway.",
        parse_mode="HTML",
    )


async def handle_free_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Generic text router — currently only handles the 'awaiting name' state."""
    giveaway_id = context.user_data.get("awaiting_name_for")
    if not giveaway_id:
        return  # not something this handler cares about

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

    # Acknowledge immediately while the dedicated Groq name classifier runs.
    # A single model call is used; ambiguous/low-confidence results go to
    # human review rather than consuming another quota-limited call.
    ack = await update.message.reply_text("⏳ Checking your entry…")

    telegram_user = update.effective_user
    identity_parts = [
        f"Profile name: {getattr(telegram_user, 'full_name', '') or ''}",
        f"Username: {telegram_user.username}" if getattr(telegram_user, "username", None) else "",
        f"Submitted entry name: {name}",
    ]
    identity_text = "\n".join(part for part in identity_parts if part)
    rec, status = await participant_service.register(
        giveaway_id, telegram_user.id, name, identity_text=identity_text
    )
    context.user_data.pop("awaiting_name_for", None)

    try:
        await ack.delete()
    except Exception:
        pass  # never let a failed cleanup of the ack message block the real result

    if status == "already_registered":
        await update.message.reply_text("ℹ️ You've already entered this giveaway.")
        return

    giveaway = await giveaway_service.get(giveaway_id)
    if status == "approved":
        community = context.bot_data.get("community_service")
        if community is not None:
            try:
                await community.qualify_referral(update.effective_user.id)
                await community.claim_mission(update.effective_user.id, "first_entry")
            except Exception:
                pass  # community rewards must never block a valid entry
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
            "✅ You're in! Your entry has been approved.\n\n" + participant_card(name, update.effective_user.id, 0),
            parse_mode="HTML",
        )
        # Approved participant -> contestant profile in the voting channel.
        # A failed Telegram send stays retryable; do not claim it is already
        # visible when the channel rejected the post.
        contestant_service: ContestantService = context.bot_data["contestant_service"]
        published = await contestant_service.publish_if_needed(context.bot, giveaway_id, rec.id)
        if not published:
            latest = await participant_service.records.get(rec.id)
            if latest is not None and not latest.data.get("published"):
                await update.message.reply_text(
                    "⚠️ Your entry is approved, but Telegram did not accept the voting-channel post yet. "
                    "The bot has notified the host and will retry automatically."
                )
    elif status == "rejected":
        await update.message.reply_text(
            "❌ You are not eligible with this name. Please try another name.",
            reply_markup=resubmit_keyboard(giveaway_id),
        )
    else:  # pending_review
        notifier = context.bot_data.get("moderation_event_notifier")
        delivered: set[int] = set()
        expected: set[int] = set()
        if giveaway is not None and notifier is not None:
            host_id = int(giveaway.data.get("host_id", 0) or 0)
            owner_id = int(getattr(notifier, "owner_id", CONFIG.owner_id) or CONFIG.owner_id)
            if owner_id > 0:
                expected.add(owner_id)
            if host_id > 0:
                expected.add(host_id)
            try:
                sent_to = await notifier.notify_name_manual_review(
                    user=update.effective_user,
                    giveaway_id=giveaway_id,
                    giveaway_title=giveaway.data.get("title", "Giveaway"),
                    submitted_name=name,
                    participant_id=rec.id,
                    category=str(
                        rec.data.get("moderation_detail")
                        or "Ambiguous or low-confidence display-name signal"
                    ),
                    host_id=host_id,
                )
                delivered.update(int(item) for item in sent_to)
            except Exception:
                logger.exception(
                    "Manual review notification failed for participant %s in giveaway %s",
                    rec.id, giveaway_id,
                )
        else:
            logger.error(
                "Manual review notifier or giveaway is unavailable for participant %s in giveaway %s",
                rec.id, giveaway_id,
            )

        notification_pending = (
            notifier is None or giveaway is None or not expected.issubset(delivered)
        )
        await participant_service.records.update(
            rec.id,
            data={
                "moderation_review_notified_to": sorted(delivered),
                "moderation_review_notification_pending": notification_pending,
                "moderation_review_notify_after": time.time() + 300 if notification_pending else 0,
                "moderation_review_notification_attempts": 1,
            },
        )

        if rec.data.get("moderation_retry_pending"):
            if not notification_pending:
                await update.message.reply_text(
                    "⏳ Your AI safety check is temporarily busy. The giveaway host and Main Owner "
                    "have also received a private review card and can decide now. The Bot will keep "
                    "retrying the AI check automatically; you do not need to resubmit."
                )
            else:
                await update.message.reply_text(
                    "⏳ Your AI safety check is temporarily busy. The Bot will retry automatically, "
                    "and will also retry delivery of the host/Owner review notification. "
                    "You do not need to resubmit."
                )
        elif not notification_pending:
            await update.message.reply_text(
                "🛡 Your entry needs a quick safety review. The giveaway host and Main Owner "
                "have received a private review card; one of them will decide."
            )
        else:
            await update.message.reply_text(
                "🛡 Your entry is saved and needs a safety review. The Bot could not confirm delivery "
                "of every reviewer DM yet, and will retry notifying them. You do not need to resubmit."
            )

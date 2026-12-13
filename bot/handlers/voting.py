"""
handlers/voting.py
Publishing approved participants to the giveaway channel and handling
vote button presses (spec 12, 22-23).
"""
from __future__ import annotations
from utils.telegram_helpers import safe_edit
from telegram import Update
from telegram.error import BadRequest, TelegramError
from telegram.ext import ContextTypes
from security.callbacks import decode
from security.rate_limit import reject_if_limited
from services.giveaway_service import GiveawayService
from services.vote_service import VoteService, VoteError
from services.membership_service import MembershipService
from services.anti_abuse import AntiAbuseService
from utils.formatting import participant_card
from utils.keyboards import vote_button, vote_confirmation_keyboard


async def publish_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Manual catch-up publish (e.g. approvals that landed while the bot's
    channel permissions were broken). Normal approvals publish automatically
    now — see services/contestant_service.py."""
    giveaway_service: GiveawayService = context.bot_data["giveaway_service"]
    contestant_service = context.bot_data["contestant_service"]
    if not context.args:
        await update.message.reply_text("Usage: /publish <giveaway_id>")
        return
    giveaway_id = context.args[0]
    if not await giveaway_service.is_host(giveaway_id, update.effective_user.id):
        await update.message.reply_text("❌ Only the host can publish this giveaway.")
        return
    posted = await contestant_service.publish_all_pending(context.bot, giveaway_id)
    if posted == 0:
        await update.message.reply_text("Nothing new to publish — every approved entry is already in the channel.")
    else:
        await update.message.reply_text(f"✅ Published {posted} new participant(s).")


async def begin_vote_flow(update: Update, context: ContextTypes.DEFAULT_TYPE, participant_id: str, message=None):
    """Resolve a channel Vote deep-link and ask for explicit confirmation in DM."""
    message = message or update.effective_message
    user = update.effective_user
    if user is None or message is None:
        return
    vote_service: VoteService = context.bot_data["vote_service"]
    participant = await vote_service.records.get(participant_id)
    if participant is None or participant.type != "PARTICIPANT":
        await message.reply_text("This entry is no longer available.")
        return
    giveaway_id = str(participant.data.get("giveaway_id", ""))
    giveaway_service: GiveawayService = context.bot_data["giveaway_service"]
    giveaway = await giveaway_service.get(giveaway_id)
    if giveaway is None or giveaway.data.get("state") != "ACTIVE":
        await message.reply_text("This giveaway has ended.")
        return
    if participant.status != "approved" or participant.data.get("disqualified"):
        await message.reply_text("This entry is not available for voting.")
        return
    if int(participant.data.get("telegram_id", 0) or 0) == int(user.id):
        await message.reply_text("You cannot vote for your own entry.")
        return

    from utils.formatting import esc
    display_name = esc(str(participant.data.get("name") or "Approved entry"))
    title = esc(str(giveaway.data.get("title") or "Giveaway"))
    text = (
        f"<b>{title}</b>\\n\\n"
        f"You selected <b>{display_name}</b>.\\n"
        "Confirm below to submit your vote. Your vote is not counted until you confirm "
        "and the required channel membership checks pass."
    )
    await message.reply_text(
        text,
        parse_mode="HTML",
        reply_markup=vote_confirmation_keyboard(participant_id),
    )


async def vote_confirm_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Count a vote only from the bot DM after an explicit confirmation."""
    query = update.callback_query
    _, args = decode(query.data)
    participant_id = args[0] if args else ""
    anti_abuse: AntiAbuseService = context.bot_data["anti_abuse"]

    if not participant_id:
        await query.answer("Invalid vote request.", show_alert=True)
        return
    if anti_abuse.is_replay(query.id):
        await query.answer("Already processed.", show_alert=False)
        return
    if not anti_abuse.allow_vote(update.effective_user.id):
        await query.answer("Please slow down and try again shortly.", show_alert=True)
        return

    try:
        await query.answer("Checking your eligibility…")
    except BadRequest:
        pass

    vote_service: VoteService = context.bot_data["vote_service"]
    giveaway_service: GiveawayService = context.bot_data["giveaway_service"]
    membership_service: MembershipService = context.bot_data["membership_service"]
    user = update.effective_user

    participant = await vote_service.records.get(participant_id)
    if participant is None or participant.type != "PARTICIPANT":
        await query.message.reply_text("This entry is no longer available.")
        return
    giveaway_id = str(participant.data.get("giveaway_id", ""))
    giveaway = await giveaway_service.get(giveaway_id)
    if giveaway is None or giveaway.data.get("state") != "ACTIVE":
        await query.message.reply_text("This giveaway has ended.")
        return
    if participant.status != "approved" or participant.data.get("disqualified"):
        await query.message.reply_text("This entry is not available for voting.")
        return
    if int(participant.data.get("telegram_id", 0) or 0) == int(user.id):
        await query.message.reply_text("You cannot vote for your own entry.")
        return

    required_channels = giveaway.data.get("required_channels") or []
    try:
        membership_status, details = await membership_service.check_membership_of_all(
            user.id, required_channels
        )
    except Exception:
        membership_status, details = "unknown", []
    if membership_status == "unknown":
        await query.message.reply_text(
            "Telegram could not verify your channel membership right now. "
            "Your vote has not been counted. Please try again.",
            reply_markup=vote_confirmation_keyboard(participant_id),
        )
        return
    if membership_status == "not_member":
        await query.message.reply_text(
            "Join the required giveaway channel(s), then return here and confirm your vote. "
            "Your vote has not been counted.",
            reply_markup=vote_confirmation_keyboard(participant_id),
        )
        return

    try:
        vote_record = await vote_service.cast_vote(
            giveaway_id,
            participant_id,
            user.id,
            voter_name=user.full_name,
            voter_username=user.username or "",
        )
    except VoteError as exc:
        code = str(exc)
        messages = {
            "already_voted": "You have already voted according to this giveaway's voting rule.",
            "self_vote": "You cannot vote for your own entry.",
            "invalid_participant": "This entry is not part of this giveaway.",
            "not_approved": "This entry is not approved for voting.",
            "disqualified": "This entry is no longer eligible for votes.",
        }
        await query.message.reply_text(messages.get(code, "Could not register your vote. Please try again."))
        return
    except Exception:
        await query.message.reply_text("We could not complete your vote right now. Please try again.")
        raise

    contestant_service = context.bot_data.get("contestant_service")
    if contestant_service:
        try:
            await contestant_service.refresh_card(context.bot, participant_id)
        except Exception:
            pass

    creator_sync = context.bot_data.get("creator_sync")
    if creator_sync:
        try:
            await creator_sync.enqueue_vote_details(giveaway_id, participant, user, vote_record.id)
        except Exception:
            pass

    await query.message.reply_text("✅ Your vote has been recorded successfully.")


async def vote_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Legacy callback compatibility. New channel cards use bot deep links only."""
    query = update.callback_query
    try:
        await query.answer(
            "Please open the bot from the Vote button to confirm your vote.",
            show_alert=True,
        )
    except BadRequest:
        pass


async def check_vote_membership_callback(update:Update,context:ContextTypes.DEFAULT_TYPE):
    query=update.callback_query
    _,args=decode(query.data)
    giveaway_id=args[0] if args else ""
    participant_id=context.user_data.get("pending_vote_participant_id")
    participant=await context.bot_data["records"].get(participant_id) if participant_id else None
    if not participant or participant.data.get("giveaway_id")!=giveaway_id:
        await query.answer("Vote session expired. Reopen the channel Vote button.",show_alert=True);return
    giveaway=await context.bot_data["giveaway_service"].get(giveaway_id)
    if not giveaway or giveaway.data.get("state")!="ACTIVE":
        await query.answer("This giveaway has ended.",show_alert=True);return
    status,details=await context.bot_data["membership_service"].check_membership_of_all(
        update.effective_user.id,giveaway.data.get("required_channels") or [])
    if status=="unknown":
        await query.answer("Telegram still cannot verify membership. Nothing was counted; retry shortly.",show_alert=True);return
    if status=="not_member":
        targets=[]
        for channel_id in details:
            try:
                chat=await context.bot.get_chat(channel_id)
                url=f"https://t.me/{chat.username}" if chat.username else getattr(chat,"invite_link",None)
                if not url and chat.type=="channel":
                    try:url=(await context.bot.create_chat_invite_link(chat.id)).invite_link
                    except Exception:url=None
                targets.append((str(channel_id),url))
            except Exception:targets.append((str(channel_id),None))
        await query.answer("Join every required channel first.",show_alert=True)
        await query.edit_message_reply_markup(reply_markup=vote_membership_gate_keyboard(giveaway_id,targets))
        return
    await query.answer("Membership verified.")
    await query.edit_message_text(
        "✅ <b>MEMBERSHIP VERIFIED</b>\n\n"
        f"Selected entry: <b>{esc(participant.data.get('name'))}</b>\n\nConfirm your vote below.",
        parse_mode="HTML",reply_markup=vote_confirmation_keyboard(participant_id))

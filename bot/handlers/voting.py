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
from config import CONFIG
from security.callbacks import decode
from security.rate_limit import reject_if_limited
from services.giveaway_service import GiveawayService
from services.vote_service import VoteService, VoteError
from services.membership_service import MembershipService, get_vote_required_channels
from services.anti_abuse import AntiAbuseService
from utils.formatting import participant_card
from utils.keyboards import (
    vote_button, vote_confirmation_keyboard, vote_membership_gate_keyboard,
)


def _vote_required_channels(giveaway) -> list[int | str]:
    """Include the bot-wide gate, campaign gates and the voting channel itself."""
    return get_vote_required_channels(giveaway, CONFIG.required_channel)


async def _channel_join_url(bot, channel_ref) -> str | None:
    """Return an existing public/invite URL; never rotate private invite links."""
    value = str(channel_ref)
    if value.startswith("@"):
        return f"https://t.me/{value.lstrip('@')}"
    try:
        chat = await bot.get_chat(channel_ref)
        if getattr(chat, "username", None):
            return f"https://t.me/{chat.username}"
        invite_link = getattr(chat, "invite_link", None)
        return invite_link if invite_link and str(invite_link).startswith("https://t.me/") else None
    except TelegramError:
        return None


async def _show_vote_membership_gate(
    bot, message, membership_service, user_id: int, giveaway, participant_id: str
) -> str:
    required = _vote_required_channels(giveaway)
    status, missing = await membership_service.check_membership_of_all(user_id, required)
    if status == "member":
        return "member"
    targets = []
    if status == "not_member":
        for channel_ref in missing:
            url = await _channel_join_url(bot, channel_ref)
            label = str(channel_ref)
            try:
                chat = await bot.get_chat(channel_ref)
                label = getattr(chat, "title", None) or getattr(chat, "username", None) or label
            except TelegramError:
                pass
            targets.append((str(label)[:40], url))
        text = (
            "🔒 <b>CHANNEL MEMBERSHIP REQUIRED</b>\n\n"
            "Join the required channel(s) below, then tap Check Membership. "
            "Your vote will not be counted until Telegram confirms membership."
        )
    else:
        text = (
            "🔒 <b>MEMBERSHIP CHECK UNAVAILABLE</b>\n\n"
            "Telegram could not verify your membership. No vote was counted. "
            "Tap Check Membership to retry."
        )
    await message.reply_text(
        text,
        parse_mode="HTML",
        reply_markup=vote_membership_gate_keyboard(participant_id, targets),
    )
    return status


async def publish_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Manual catch-up publish (e.g. approvals that landed while the bot's
    channel permissions were broken). Normal approvals publish
    automatically now — see services/contestant_service.py — so this is a
    safety net, not the primary path, and shares the exact same idempotent
    implementation so there is one authoritative publish flow."""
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
    is_self_vote = int(participant.data.get("telegram_id", 0) or 0) == int(user.id)
    if is_self_vote and not await vote_service.self_voting_enabled(giveaway_id):
        await message.reply_text("Self-voting is disabled for this giveaway.")
        return

    membership_service = context.bot_data["membership_service"]
    membership_status = await _show_vote_membership_gate(
        context.bot, message, membership_service, user.id, giveaway, participant_id
    )
    if membership_status != "member":
        return

    from utils.formatting import esc
    display_name = esc(str(participant.data.get("name") or "Approved entry"))
    title = esc(str(giveaway.data.get("title") or "Giveaway"))
    self_note = (
        "\nThis is your own entry. Self-voting is enabled for this giveaway."
        if is_self_vote else ""
    )
    text = (
        f"<b>{title}</b>\n\n"
        f"You selected <b>{display_name}</b>.{self_note}\n"
        "Confirm below to submit your vote. Membership is checked again when you confirm."
    )
    await message.reply_text(
        text,
        parse_mode="HTML",
        reply_markup=vote_confirmation_keyboard(participant_id),
    )


async def vote_membership_check_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Re-check all required memberships, then restore the vote confirmation screen."""
    query = update.callback_query
    if query.message is None or query.message.chat.type != "private":
        await query.answer("Open the Vote button in the bot's private chat.", show_alert=True)
        return
    _, args = decode(query.data)
    participant_id = args[0] if args else ""
    if not participant_id:
        await query.answer("Invalid vote request.", show_alert=True)
        return
    await query.answer("Checking channel membership…")
    await begin_vote_flow(update, context, participant_id, message=query.message)


async def vote_confirm_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Count a vote only from the bot DM after an explicit confirmation."""
    query = update.callback_query
    if query.message is None or query.message.chat.type != "private":
        await query.answer("Open the Vote button in the bot's private chat.", show_alert=True)
        return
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

    # Acknowledge before storage/network work: callback queries expire quickly.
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
    is_self_vote = int(participant.data.get("telegram_id", 0) or 0) == int(user.id)
    if is_self_vote and not await vote_service.self_voting_enabled(giveaway_id):
        await query.message.reply_text("Self-voting is disabled for this giveaway.")
        return

    membership_status = await _show_vote_membership_gate(
        context.bot, query.message, membership_service, user.id, giveaway, participant_id
    )
    if membership_status != "member":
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
        if code == "already_voted":
            # A rapid repeat tap is expected to hit the atomic duplicate
            # guard. Replace the old confirmation instead of sending another
            # chat message, and remove the now-stale Confirm button.
            try:
                await query.message.edit_text(
                    "✅ Your vote has already been recorded for this giveaway.",
                    reply_markup=None,
                )
            except TelegramError:
                try:
                    await query.message.edit_reply_markup(reply_markup=None)
                except TelegramError:
                    pass
            return
        messages = {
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

    vote_data = getattr(vote_record, "data", {}) or {}
    switched_from = (
        str(vote_data.get("last_switch_from_participant_id") or "")
        if vote_data.get("last_vote_action") == "switched" else ""
    )
    refreshed_participant_ids = list(dict.fromkeys(
        candidate_id for candidate_id in (switched_from, participant_id) if candidate_id
    ))
    confirmation_text = (
        "✅ Your vote has been switched to this entry. The previous entry's vote count has been reduced."
        if switched_from else "✅ Your vote has been recorded successfully."
    )

    # The vote is durably recorded. Confirm immediately and remove the
    # keyboard before refreshing both affected channel cards/projections.
    try:
        await query.message.edit_text(confirmation_text, reply_markup=None)
    except TelegramError:
        try:
            await query.message.edit_reply_markup(reply_markup=None)
        except TelegramError:
            pass

    community = context.bot_data.get("community_service")
    if community is not None:
        try:
            await community.claim_mission(user.id, "first_vote")
        except Exception:
            pass

    contestant_service = context.bot_data.get("contestant_service")
    if contestant_service:
        for candidate_id in refreshed_participant_ids:
            try:
                await contestant_service.refresh_card(context.bot, candidate_id)
            except Exception:
                # The vote is committed; public card refresh is best-effort.
                pass

    # Creator is a versioned projection; Bot storage remains authoritative.
    creator_sync = context.bot_data.get("creator_sync")
    if creator_sync:
        try:
            await creator_sync.enqueue_vote_details(
                giveaway_id, participant, user, vote_record.id, vote_version=int(getattr(vote_record, "version", 1) or 1)
            )
        except Exception:
            pass
        for candidate_id in refreshed_participant_ids:
            try:
                latest_participant = await vote_service.records.get(candidate_id)
                if latest_participant is not None:
                    await creator_sync.enqueue_participant_snapshot(giveaway_id, latest_participant)
            except Exception:
                # A projection outage never rolls back or blocks an accepted Bot vote.
                pass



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

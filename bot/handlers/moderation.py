"""handlers/moderation.py — manual review APPROVE/REJECT buttons (spec 20-21).

Fix: previously only names the AI/local-filter marked "pending_review" ever
got a review card with buttons — a clean auto-approve or auto-reject (e.g.
a name the local filter or AI flagged as clearly bad, including bad words
in other languages) never surfaced to a human at all, so a host had no way
to catch a false positive/negative. Now EVERY registration decision posts
a review card to the review chat, and admins can approve/reject (i.e.
override) regardless of what the automated decision was.
"""
from __future__ import annotations
from utils.telegram_helpers import safe_edit, current_html
from telegram import Update
from telegram.error import BadRequest
from telegram.ext import ContextTypes
from security.callbacks import decode
from security.permissions import Permissions
from services.participant_service import ParticipantService
from services.notification_service import NotificationService
from services.giveaway_service import GiveawayService


async def review_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    action, args = decode(query.data)
    if len(args) != 1:
        await query.answer("Invalid review reference.", show_alert=True)
        return
    participant_id = args[0]
    try:
        await query.answer("Processing review…")
    except BadRequest:
        pass

    participant_service: ParticipantService = context.bot_data["participant_service"]
    giveaway_service: GiveawayService = context.bot_data["giveaway_service"]
    permissions: Permissions = context.bot_data["permissions"]
    notifications: NotificationService = context.bot_data["notifications"]

    participant = await participant_service.records.get(participant_id)
    if participant is None:
        await safe_edit(query, "This review is no longer available.", parse_mode="HTML", reply_markup=None)
        return

    giveaway_id = participant.data["giveaway_id"]

    # CRITICAL: verify the clicker is currently an admin of the configured
    # review chat — never trust that this button was only shown to admins.
    # Global bot admins may action the owner's centralized moderation queue;
    # giveaway-local review admins remain authorized as before.
    is_reviewer = permissions.is_bot_admin(update.effective_user.id) or await permissions.is_review_admin(
        giveaway_id, update.effective_user.id
    )
    if not is_reviewer:
        if query.message is not None and callable(getattr(query.message, "reply_text", None)):
            await query.message.reply_text("❌ Only authorized review administrators can act on this.")
        return

    giveaway = await giveaway_service.get(giveaway_id)
    title = giveaway.data.get("title") if giveaway else "the giveaway"
    previous_status = participant.status

    # High-confidence severe name matches are final for that entry. Do not let
    # a stale/forged callback bypass the hard local/AI policy decision.
    if action == "review_ok" and participant.data.get("severe_moderation"):
        if query.message is not None:
            await query.message.reply_text("High-risk name rejections cannot be overridden from the review queue.")
        return

    # Atomic decision: only the first authorized action can win. Duplicate
    # buttons from a retry or mirrored card become harmless after this transition.
    decision = "approved" if action == "review_ok" else "rejected"
    decided = await participant_service.decide_review(
        participant_id, update.effective_user.id, decision, reason="Manual review"
    )
    if decided is None:
        try:
            await safe_edit(query, current_html(query.message) + "\\n\\n<i>This entry already has a final decision.</i>", parse_mode="HTML", reply_markup=None)
        except Exception:
            pass
        return

    participant = decided
    channel_entry_removed = True
    if decision == "approved":
        new_label = "✅ APPROVED"
        if previous_status != "approved":
            await notifications.participant_approved(participant.data["telegram_id"], title)
        contestant_service = context.bot_data.get("contestant_service")
        if contestant_service is not None:
            await contestant_service.publish_if_needed(context.bot, giveaway_id, participant_id)
        community = context.bot_data.get("community_service")
        if community is not None:
            try:
                await community.qualify_referral(int(participant.data["telegram_id"]))
                await community.claim_mission(int(participant.data["telegram_id"]), "first_entry")
            except Exception:
                pass
    else:
        new_label = "❌ REJECTED"
        contestant_service = context.bot_data.get("contestant_service")
        if contestant_service is not None:
            channel_entry_removed = await contestant_service.remove_published_entry(context.bot, participant_id)
        if previous_status != "rejected":
            await notifications.participant_rejected(participant.data["telegram_id"], title, "Manual review")
            notifier = context.bot_data.get("moderation_event_notifier")
            if notifier is not None:
                await notifier.notify_manual_name_rejection(
                    telegram_id=participant.data["telegram_id"],
                    giveaway_id=giveaway_id,
                    giveaway_title=title,
                    submitted_name=participant.data.get("name", ""),
                )

    creator_sync = context.bot_data.get("creator_sync")
    if creator_sync is not None:
        try:
            creator_sync_user = type(
                "TelegramUser",
                (),
                {
                    "id": participant.data.get("telegram_id"),
                    "username": participant.data.get("username"),
                    "full_name": participant.data.get("name", ""),
                },
            )()
            await creator_sync.enqueue_participant(giveaway_id, participant, creator_sync_user, decision)
        except Exception:
            pass

    base_text = current_html(query.message).split("\\n\\n🔘")[0]
    cleanup_text = ""
    if decision == "rejected":
        cleanup_text = (
            "\\n🧹 <b>Voting-channel entry:</b> removed"
            if channel_entry_removed
            else "\\n⚠️ <b>Voting-channel entry:</b> rejected, but Telegram did not confirm message deletion"
        )
    final_text = (
        f"{base_text}\\n\\n🔘 <b>Final decision: {new_label}</b>"
        f" (reviewer: <code>{update.effective_user.id}</code>){cleanup_text}"
    )
    await safe_edit(query, final_text, parse_mode="HTML", reply_markup=None)


async def photo_review_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Approve/reject a submitted image without changing entry status."""
    query = update.callback_query
    action, args = decode(query.data)
    if len(args) != 1:
        await query.answer("Invalid photo review reference.", show_alert=True)
        return
    if action not in {"photo_ok", "photo_no"}:
        await query.answer("Invalid photo review action.", show_alert=True)
        return
    review_id = args[0]
    try:
        await query.answer("Processing photo review…")
    except BadRequest:
        pass
    participant_service: ParticipantService = context.bot_data["participant_service"]
    permissions: Permissions = context.bot_data["permissions"]
    review = await participant_service.records.get(review_id)
    if review is None or review.type != "PHOTO_REVIEW":
        if query.message is not None:
            await query.message.reply_text("This photo review is no longer available.")
        return
    giveaway_id = review.data.get("giveaway_id")
    is_reviewer = permissions.is_bot_admin(update.effective_user.id) or await permissions.is_review_admin(
        giveaway_id, update.effective_user.id
    )
    if not is_reviewer:
        if query.message is not None and callable(getattr(query.message, "reply_text", None)):
            await query.message.reply_text("❌ Only authorized review administrators can act on this.")
        return

    decision = "approved" if action == "photo_ok" else "rejected"
    decided = await participant_service.records.try_transition(
        review_id, "pending", decision,
        data={"reviewed_by": int(update.effective_user.id), "decision_reason": "Manual photo review"},
    )
    if decided is None:
        try:
            await safe_edit(query, current_html(query.message) + "\\n\\n<i>This photo already has a final decision.</i>", parse_mode="HTML", reply_markup=None)
        except Exception:
            pass
        return

    participant_id = review.data.get("participant_id")
    participant = await participant_service.records.get(participant_id) if participant_id else None
    if participant is not None:
        await participant_service.records.update(
            participant_id,
            data={
                "photo_status": decision,
                "photo_reviewed_by": int(update.effective_user.id),
                "photo_review_decision": decision,
            },
        )
    await participant_service.audit.log(
        f"image_content_manual_{decision}", int(update.effective_user.id),
        giveaway_id=giveaway_id, details={"participant_id": participant_id, "photo_review_id": review_id},
    )

    telegram_id = int(review.data.get("telegram_id") or 0)
    try:
        await context.bot.send_message(
            chat_id=telegram_id,
            text=(
                "✅ Your submitted photo has been approved."
                if decision == "approved"
                else "❌ Your submitted photo was not approved. Your giveaway entry itself is unchanged."
            ),
        )
    except Exception:
        pass

    label = "✅ PHOTO APPROVED" if decision == "approved" else "❌ PHOTO REJECTED"
    try:
        await safe_edit(
            query, current_html(query.message) + f"\n\n<b>Final decision:</b> {label}",
            parse_mode="HTML", reply_markup=None,
        )
    except Exception:
        pass
    # The callback was acknowledged before storage and Telegram operations.

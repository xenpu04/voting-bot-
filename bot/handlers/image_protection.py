"""Participant image moderation with its own atomic review records.

Photo decisions never approve/reject the participant's giveaway entry. Shared
review chats see only a masked account reference; the Main Owner receives the
identity details privately.
"""
from __future__ import annotations

from telegram import Update
from telegram.ext import ContextTypes

from config import CONFIG
from services.giveaway_service import GiveawayService
from services.participant_service import ParticipantService
from services.image_moderation import ImageModerationService
from services.ai_moderation import Classification
from utils.helpers import clear_awaiting_states
from utils.formatting import esc, spoiler_mask
from utils.keyboards import photo_review_buttons


def _masked_id(telegram_id: int) -> str:
    digits = str(abs(int(telegram_id)))
    return f"••••{digits[-4:].zfill(4)}"


async def submitphoto_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text(
            "Usage: send /submitphoto <giveaway_id>, then send your photo."
        )
        return
    giveaway_id = context.args[0]
    giveaway_service: GiveawayService = context.bot_data["giveaway_service"]
    giveaway = await giveaway_service.get(giveaway_id)
    if giveaway is None or giveaway.data.get("state") != "ACTIVE":
        await update.message.reply_text("❌ That giveaway doesn't exist or has ended.")
        return
    if not giveaway.data.get("image_protection"):
        await update.message.reply_text("This giveaway does not require photo moderation.")
        return

    participant_service: ParticipantService = context.bot_data["participant_service"]
    participant = await participant_service.get_active_entry(giveaway_id, update.effective_user.id)
    if participant is None or participant.status != "approved":
        await update.message.reply_text("❌ You need an approved giveaway entry before submitting a photo.")
        return

    clear_awaiting_states(context.user_data)
    context.user_data["awaiting_photo_for"] = giveaway_id
    await update.message.reply_text("📸 Send the photo now for review.")


async def handle_photo_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Consume a photo submission only when an explicit submit flow is active."""
    giveaway_id = context.user_data.get("awaiting_photo_for")
    if not giveaway_id or not update.message.photo:
        return False

    participant_service: ParticipantService = context.bot_data["participant_service"]
    image_moderation: ImageModerationService = context.bot_data["image_moderation"]
    giveaway_service: GiveawayService = context.bot_data["giveaway_service"]
    participant = await participant_service.get_active_entry(giveaway_id, update.effective_user.id)
    giveaway = await giveaway_service.get(giveaway_id)
    context.user_data.pop("awaiting_photo_for", None)

    if participant is None or participant.status != "approved":
        await update.message.reply_text("❌ An approved entry is required before photo submission.")
        return True
    if giveaway is None or giveaway.data.get("state") != "ACTIVE" or not giveaway.data.get("image_protection"):
        await update.message.reply_text("❌ Photo submission is no longer enabled for this giveaway.")
        return True

    pending_reviews = await participant_service.records.find("PHOTO_REVIEW", participant_id=participant.id)
    if any(item.status == "pending" for item in pending_reviews):
        await update.message.reply_text("🛡 Your earlier photo is already waiting for review. Please wait for that decision.")
        return True

    file_id = update.message.photo[-1].file_id
    try:
        classification, reason = await image_moderation.classify_photo(file_id)
    except Exception:
        classification, reason = Classification.UNCERTAIN, "Image moderation service unavailable."

    await participant_service.records.update(participant.id, data={"photo_file_id": file_id})

    if classification == Classification.SAFE:
        await participant_service.records.update(
            participant.id, data={"photo_status": "approved", "photo_moderation_reason": ""}
        )
        await update.message.reply_text("✅ Photo accepted.")
        return True

    if classification == Classification.REJECT:
        await participant_service.records.update(
            participant.id, data={"photo_status": "rejected", "photo_moderation_reason": str(reason)[:500]}
        )
        await update.message.reply_text("❌ Photo not accepted. Please submit a different photo.")
        await participant_service.audit.log(
            "image_content_rejected", update.effective_user.id, giveaway_id=giveaway_id,
            details={"participant_id": participant.id, "reason_category": "image_policy_rejection"},
        )
        return True

    # The photo has a separate review record so its Approve/Reject controls
    # cannot change the participant's existing approved entry status.
    review = await participant_service.records.save(
        "PHOTO_REVIEW",
        {
            "giveaway_id": giveaway_id,
            "participant_id": participant.id,
            "telegram_id": int(update.effective_user.id),
            "photo_file_id": file_id,
            "moderation_reason": str(reason or "Manual image review required")[:500],
        },
        status="pending",
    )
    await participant_service.records.update(
        participant.id, data={"photo_status": "pending_review", "photo_review_id": review.id}
    )
    await participant_service.audit.log(
        "image_content_pending_review", update.effective_user.id, giveaway_id=giveaway_id,
        details={"participant_id": participant.id, "photo_review_id": review.id},
    )
    await update.message.reply_text("🛡 Your photo needs a manual review. Your giveaway entry remains unchanged.")

    review_chat_id = giveaway.data.get("review_chat_id")
    owner_id = int(CONFIG.owner_id)
    telegram_id = int(update.effective_user.id)
    title = esc(giveaway.data.get("title") or "Giveaway")
    reason_text = esc(str(reason or "Manual review required")[:500])
    owner_caption = (
        f"🛡 <b>PHOTO REVIEW · OWNER PRIVATE</b>\n\n"
        f"🎁 <b>Giveaway:</b> {title}\n"
        f"🧾 <b>Giveaway ID:</b> <code>{esc(giveaway_id)}</code>\n"
        f"👤 <b>Participant:</b> {esc(participant.data.get('name') or 'Not provided')}\n"
        f"🆔 <b>Telegram ID:</b> <code>{telegram_id}</code>\n"
        f"🔗 <a href=\"tg://user?id={telegram_id}\">Open profile</a>\n"
        f"🤖 <b>Review reason:</b> {reason_text}\n"
        "The participant entry itself remains approved."
    )
    shared_caption = (
        f"🛡 <b>PHOTO REVIEW</b>\n\n"
        f"🎁 <b>Giveaway:</b> {title}\n"
        f"🧾 <b>Giveaway ID:</b> <code>{esc(giveaway_id)}</code>\n"
        f"👤 <b>Participant:</b> Hidden · Main Owner only\n"
        f"🔐 <b>Account reference:</b> <code>{_masked_id(telegram_id)}</code>\n"
        f"🤖 <b>Review reason:</b> {reason_text}\n"
        "The participant entry itself remains approved."
    )

    if review_chat_id is not None and int(review_chat_id) == owner_id:
        await context.bot.send_photo(
            chat_id=owner_id, photo=file_id, caption=owner_caption,
            parse_mode="HTML", reply_markup=photo_review_buttons(review.id),
        )
    else:
        destination = int(review_chat_id) if review_chat_id is not None else owner_id
        caption = shared_caption if destination != owner_id else owner_caption
        await context.bot.send_photo(
            chat_id=destination, photo=file_id, caption=caption,
            parse_mode="HTML", reply_markup=photo_review_buttons(review.id),
        )
        if destination != owner_id:
            # Main Owner receives a private copy with the full identity.
            await context.bot.send_photo(
                chat_id=owner_id, photo=file_id, caption=owner_caption,
                parse_mode="HTML", reply_markup=photo_review_buttons(review.id),
            )
    return True

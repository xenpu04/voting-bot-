"""Manual payment submission and authorized Payment Admin review."""
from __future__ import annotations
from telegram import Update
from telegram.ext import ContextTypes
from config import CONFIG
from security.callbacks import decode
from services.payment_service import PaymentError
from utils.formatting import payment_verification_card_text,esc
from utils.keyboards import payment_review_buttons


async def payment_done_callback(update:Update,context:ContextTypes.DEFAULT_TYPE):
    q=update.callback_query;_,args=decode(q.data)
    plan_id=args[0] if args else ""
    if not CONFIG.payments_enabled:
        await q.answer("Payments are disabled.",show_alert=True);return
    plan=await context.bot_data["records"].get(plan_id)
    if not plan or plan.type!="PREMIUM_PLAN" or not plan.data.get("active"):
        await q.answer("Plan unavailable.",show_alert=True);return
    context.user_data["awaiting_payment_proof_for"]=plan_id
    await q.answer()
    await q.message.reply_text("Send a clear payment screenshot as a photo. Premium is activated only after an authorized Payment Admin verifies it.")


async def handle_payment_reference_text(update:Update,context:ContextTypes.DEFAULT_TYPE):
    plan_id=context.user_data.get("awaiting_payment_reference_for")
    if not plan_id:return False
    reference=(update.effective_message.text or "").strip()
    if not 4<=len(reference)<=100:
        await update.effective_message.reply_text("Payment reference must be 4–100 characters.");return True
    proof=context.user_data.get("payment_proof_file_id")
    try:
        payment=await context.bot_data["payment_service"].submit_payment(update.effective_user.id,plan_id,reference,proof)
    except PaymentError:
        await update.effective_message.reply_text("Payment request could not be submitted. The plan may have expired.");return True
    context.user_data.pop("awaiting_payment_reference_for",None)
    context.user_data.pop("payment_proof_file_id",None)
    await update.effective_message.reply_text("Payment proof submitted. Premium will remain inactive until verification.")
    shared=CONFIG.moderation_alert_chat_id or CONFIG.moderation_log_chat_id
    if shared:
        card=payment_verification_card_text(update.effective_user.id, None, payment.data.get("amount_inr",0), reference,payment.created_at)
        await context.bot.send_message(shared,card,parse_mode="HTML",reply_markup=payment_review_buttons(payment.id))
    return True


async def payment_review_callback(update:Update,context:ContextTypes.DEFAULT_TYPE):
    q=update.callback_query;action,args=decode(q.data)
    payment_id=args[0] if args else ""
    permissions=context.bot_data["permissions"]
    if not permissions.is_payment_admin(update.effective_user.id):
        await q.answer("Payment Admin access required.",show_alert=True);return
    if action=="pay_ok":
        try:
            account,previous,new=await context.bot_data["payment_service"].approve(payment_id,update.effective_user.id)
        except PaymentError as exc:
            await q.answer(f"Not approved: {exc}",show_alert=True);return
        await q.answer("Payment approved; Premium activated.",show_alert=True)
        try: await q.edit_message_reply_markup(reply_markup=None)
        except Exception: pass
        await context.bot_data["notifications"].premium_activated(account.data["user_id"],account.data.get("plan_id") or "Premium",new)
    elif action=="pay_no":
        try: payment=await context.bot_data["payment_service"].reject(payment_id,update.effective_user.id,"Payment proof could not be verified")
        except PaymentError:
            await q.answer("Payment is no longer pending.",show_alert=True);return
        await q.answer("Payment rejected.",show_alert=True)
        try: await q.edit_message_reply_markup(reply_markup=None)
        except Exception: pass
        await context.bot_data["notifications"].payment_rejected(payment.data["user_id"],"Payment proof could not be verified")
    else:
        await q.answer("Unknown payment action.",show_alert=True)

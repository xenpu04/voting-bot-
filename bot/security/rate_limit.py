"""Callback-friendly rate limit response helper."""
async def reject_if_limited(update,allowed,message="⏳ Please slow down and try again."):
    if allowed: return False
    if update.callback_query: await update.callback_query.answer(message,show_alert=True)
    elif update.effective_message: await update.effective_message.reply_text(message)
    return True

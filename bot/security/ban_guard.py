"""Application-wide guard for users with a persistent bot ban."""
from __future__ import annotations

from telegram import Update
from telegram.ext import ApplicationHandlerStop, ContextTypes


async def persistent_user_ban_guard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Stop every bot interaction from a permanently banned Telegram user."""
    user = update.effective_user
    ban_service = context.bot_data.get("user_ban_service")
    if user is None or ban_service is None or not ban_service.is_banned(user.id):
        return

    query = update.callback_query
    if query is not None:
        try:
            await query.answer("Access to this bot has been permanently blocked.", show_alert=True)
        except Exception:
            pass
    elif update.inline_query is not None:
        try:
            await update.inline_query.answer([])
        except Exception:
            pass
    elif update.effective_message is not None:
        # Do not let a banned user's group messages trigger bot replies.
        if update.effective_message.chat.type == "private":
            try:
                await update.effective_message.reply_text(
                    "⛔ Access to this bot has been permanently blocked."
                )
            except Exception:
                pass

    raise ApplicationHandlerStop

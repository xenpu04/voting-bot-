"""Basic bot commands and start entry point."""
from telegram import Update
from telegram.ext import ContextTypes
from bot.keyboards.main_menu import build_main_menu


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Welcome the user and show the main menu."""
    message = update.effective_message
    user = update.effective_user
    if message is None or user is None:
        return
    name = (user.first_name or "there").strip()
    await message.reply_text(
        f"Welcome, {name}!\n\n"
        "Choose a section below. Some sections are intentionally awaiting their full flow specification.",
        reply_markup=build_main_menu(),
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_message is not None:
        await update.effective_message.reply_text("Use /start to open the menu. Use /cancel to exit a setup flow.")


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_message is None:
        return
    context.user_data.clear()
    await update.effective_message.reply_text(
        "Current setup flow cancelled.",
        reply_markup=build_main_menu(),
    )

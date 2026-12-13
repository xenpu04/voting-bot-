"""Telegram bot entry point for the isolated starter project."""
from __future__ import annotations
import logging
import os
from dotenv import load_dotenv
from telegram.ext import Application, CommandHandler, MessageHandler, filters
from bot.config import Settings
from bot.handlers.menu import menu_message
from bot.handlers.start import cancel, help_command, start

# Load a local .env when running on a workstation. Railway injects environment variables.
load_dotenv()

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO").upper(), format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")
logger = logging.getLogger(__name__)


def build_application() -> Application:
    """Build the PTB application without starting polling."""
    settings = Settings.from_env()
    if not settings.bot_token:
        raise RuntimeError("BOT_TOKEN is missing. Configure a separate test-bot token.")
    application = Application.builder().token(settings.bot_token).build()
    application.bot_data["settings"] = settings
    application.add_handler(CommandHandler('start', start))
    application.add_handler(CommandHandler('help', help_command))
    application.add_handler(CommandHandler('cancel', cancel))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, menu_message))
    return application


def main() -> None:
    application = build_application()
    logger.info("Starting isolated voting-bot starter in polling mode.")
    application.run_polling(allowed_updates=["message", "callback_query", "my_chat_member"])


if __name__ == "__main__":
    main()

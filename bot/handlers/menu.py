"""Main menu routing with honest not-configured responses."""
from telegram import Update
from telegram.ext import ContextTypes

MENU_COPY = {
    "🎯 Giveaways": "Giveaway list and creation wizard are being specified from your screenshots.",
    "💎 Go Premium": "Premium plans and entitlements are pending their full screenshots. Payments are disabled.",
    "👤 My Profile": "Telegram identity is available from this chat. Persistent profile history is being added after database design.",
    "📡 Channels": "Channel connection and permission flows are pending the remaining screenshots.",
    "🔗 Connect": "External bot connection is disabled until ownership and polling/webhook safeguards are specified.",
    "📣 Refer & Earn": "Referral attribution and reward rules are not configured yet.",
    "🎁 Daily Rewards": "Daily reward eligibility and cooldown rules are not configured yet.",
    "🌟 Missions": "Mission definitions and completion checks are pending.",
    "🎰 Lucky Spin": "This feature is disabled until its rules and safeguards are reviewed.",
    "🏆 Referral Top": "Referral leaderboard will be available after referral accounting is implemented.",
    "🎟 Promo Code": "Promo-code validation and redemption limits are pending.",
    "📜 My History": "History will be available after the persistent data model is connected.",
    "💎 Earn Premium Credit": "Credit earning rules are not configured yet.",
    "👛 Wallet": "Wallet and payment actions are disabled in this starter release.",
    "🛟 Request / Support": "Support categories and Owner routing are pending.",
    "🔥 Official Channel": "Official channel URL has not been configured.",
    "♡ Owner Info": "Public Owner information has not been configured.",
}


async def menu_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None:
        return
    text = (message.text or '').strip()
    response = MENU_COPY.get(text)
    if response is None:
        await message.reply_text("Use /start to open the menu or /help for commands.")
        return
    await message.reply_text(response)

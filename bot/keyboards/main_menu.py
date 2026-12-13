"""Main reply keyboard based on the first reference screenshot."""
from telegram import KeyboardButton, ReplyKeyboardMarkup

MENU_ROWS = (
    ("🎯 Giveaways", "💎 Go Premium"),
    ("👤 My Profile", "📡 Channels"),
    ("🔗 Connect",),
    ("📣 Refer & Earn",),
    ("🎁 Daily Rewards", "🌟 Missions"),
    ("🎰 Lucky Spin", "🏆 Referral Top"),
    ("🎟 Promo Code", "📜 My History"),
    ("💎 Earn Premium Credit",),
    ("👛 Wallet",),
    ("🛟 Request / Support",),
    ("🔥 Official Channel",),
    ("♡ Owner Info",),
)


def build_main_menu() -> ReplyKeyboardMarkup:
    keyboard = [[KeyboardButton(text) for text in row] for row in MENU_ROWS]
    return ReplyKeyboardMarkup(
        keyboard,
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Choose an option…",
    )

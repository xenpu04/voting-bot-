"""
handlers/giveaway.py
Giveaway listing (spec 10-12). Creation itself now lives entirely in
handlers/giveaway_wizard.py as a button-driven flow — no more typing a
pipe-delimited command with a raw channel_id. /creategiveaway (typed with
no args) and the 🎁 Create button both route to that wizard.
"""
from __future__ import annotations
from telegram import Update
from telegram.ext import ContextTypes
from services.giveaway_service import GiveawayService
from utils.formatting import esc


async def my_giveaways_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    giveaway_service: GiveawayService = context.bot_data["giveaway_service"]
    giveaways = await giveaway_service.list_active_by_host(update.effective_user.id)
    if not giveaways:
        await update.message.reply_text("You don't have any running giveaways. Tap 🎁 Giveaways → 🎁 Create to start one.")
        return
    lines = ["🎁 <b>YOUR RUNNING GIVEAWAYS</b>\n"]
    for g in giveaways:
        short_id = str(g.id).rsplit("_", 1)[-1][-6:]
        lines.append(f"🟢 {esc(g.data.get('title'))} · <code>#{esc(short_id)}</code>")
    lines.append("\nEnded giveaways are automatically removed from this running list.")
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")

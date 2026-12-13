"""Reply-keyboard menu routing to implemented bot features."""
from telegram import Update
from telegram.ext import ContextTypes
from config import CONFIG
from utils.formatting import esc
from utils.keyboards import giveaways_submenu,back_home


async def menu_message(update:Update,context:ContextTypes.DEFAULT_TYPE):
    message=update.effective_message
    if message is None:return
    text=(message.text or "").strip()
    user=update.effective_user

    if context.user_data.get("awaiting_support_request"):
        context.user_data.pop("awaiting_support_request",None)
        request=await context.bot_data["records"].save("SUPPORT_REQUEST",{
            "user_id":int(user.id),"username":user.username,"name":user.full_name,"message":text,
        },status="open")
        try:
            await context.bot.send_message(CONFIG.owner_id,
                "🛟 <b>SUPPORT REQUEST</b>\n\n"
                f"User: <code>{user.id}</code>\n"
                f"Request: <code>{esc(request.id)}</code>\n\n{esc(text[:1500])}",
                parse_mode="HTML")
        except Exception:pass
        await message.reply_text("✅ Your support request has been sent.")
        return

    if text=="🎯 Giveaways":
        await message.reply_text("🎁 <b>GIVEAWAYS</b>\n\nCreate or manage your campaigns.",parse_mode="HTML",reply_markup=giveaways_submenu());return
    if text=="💎 Go Premium":
        from handlers.premium import premium_menu_cmd
        await premium_menu_cmd(update,context);return
    if text=="👤 My Profile":
        records=context.bot_data["records"]
        campaigns=await context.bot_data["giveaway_service"].list_by_host(user.id)
        entries=await records.find("PARTICIPANT",telegram_id=int(user.id))
        votes=await records.find("VOTE",voter_id=int(user.id))
        await message.reply_text(
            "👤 <b>MY PROFILE</b>\n\n"
            f"Name: <b>{esc(user.full_name)}</b>\nUsername: @{esc(user.username or '—')}\n"
            f"Telegram ID: <code>{user.id}</code>\n"
            f"Campaigns created: <b>{len(campaigns)}</b>\nEntries: <b>{len(entries)}</b>\nVotes cast: <b>{len(votes)}</b>",
            parse_mode="HTML",reply_markup=back_home());return
    if text=="📡 Channels":
        from handlers.channel import channels_cmd
        await channels_cmd(update,context);return
    if text=="🛟 Request / Support":
        context.user_data["awaiting_support_request"]=True
        await message.reply_text("Describe your request in one message (up to 1500 characters). Send /cancel to stop.")
        return
    if text=="🔥 Official Channel":
        if CONFIG.official_channel_url:
            await message.reply_text(f"Official channel: {esc(CONFIG.official_channel_url)}",parse_mode="HTML")
        else:
            await message.reply_text("Official channel link has not been configured.")
        return
    if text=="♡ Owner Info":
        await message.reply_text(f"Service Owner ID: <code>{CONFIG.owner_id}</code>\nFor help, use Request / Support.",parse_mode="HTML");return
    if text=="📜 My History":
        records=context.bot_data["records"]
        entries=await records.find("PARTICIPANT",telegram_id=int(user.id))
        votes=await records.find("VOTE",voter_id=int(user.id))
        lines=["📜 <b>MY HISTORY</b>\n"]
        for entry in entries[-10:]:
            giveaway=await context.bot_data["giveaway_service"].get(entry.data.get("giveaway_id"))
            title=giveaway.data.get("title","Giveaway") if giveaway else "Giveaway"
            lines.append(f"• {esc(title)} · Entry: {esc(entry.status)} · Votes: {entry.data.get('votes',0)}")
        lines.append(f"\nRecorded votes cast: <b>{len(votes)}</b>")
        await message.reply_text("\n".join(lines),parse_mode="HTML");return
    if text=="🔗 Connect":
        await message.reply_text("External bot connection is disabled in this test release. The central voting bot uses one polling process.");return
    if text=="🎟 Promo Code":
        await message.reply_text("Promo codes are not activated until Owner-managed code, expiry and redemption-limit rules are configured.");return
    if text in {"💎 Earn Premium Credit","👛 Wallet","🎁 Daily Rewards","🌟 Missions","🎰 Lucky Spin","📣 Refer & Earn","🏆 Referral Top"}:
        await message.reply_text("This feature is not activated in the current release. No credit, reward or balance will be shown until its rules and persistent ledger are implemented.");return
    await message.reply_text("Use /start to open the menu or /help for available commands.")

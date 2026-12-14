"""Community rewards, referrals, virtual-credit wallet and Owner-reviewed requests.

All reward actions are private-chat-only. Credits are earned, non-transferable,
non-purchasable and have no cash value. Premium time is only activated after
the configured main Owner approves a request.
"""
from __future__ import annotations

from urllib.parse import quote

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes

from config import CONFIG
from security.callbacks import decode, encode
from utils.formatting import esc
from utils.small_caps import sc
from utils.premium_emoji import icon_id_for
from utils.telegram_helpers import safe_edit


def _button(label: str, callback_data: str) -> InlineKeyboardButton:
    icon_id = icon_id_for(label)
    visible_label = label.split(" ", 1)[1] if icon_id and " " in label else label
    kwargs = {"callback_data": callback_data}
    if icon_id:
        kwargs["icon_custom_emoji_id"] = icon_id
    try:
        return InlineKeyboardButton(sc(visible_label), **kwargs)
    except TypeError:
        return InlineKeyboardButton(sc(label), callback_data=callback_data)


def _url_button(label: str, url: str) -> InlineKeyboardButton:
    icon_id = icon_id_for(label)
    visible_label = label.split(" ", 1)[1] if icon_id and " " in label else label
    kwargs = {"url": url}
    if icon_id:
        kwargs["icon_custom_emoji_id"] = icon_id
    try:
        return InlineKeyboardButton(sc(visible_label), **kwargs)
    except TypeError:
        return InlineKeyboardButton(sc(label), url=url)


def _back_keyboard(*rows: list[InlineKeyboardButton]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([*rows, [_button("↩️ BACK TO MENU", encode("home"))]])


def _request_review_keyboard(request_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        _button("✅ APPROVE", encode("community_req", "approve", request_id)),
        _button("❌ REJECT", encode("community_req", "reject", request_id)),
    ]])


async def _edit(query, text: str, keyboard: InlineKeyboardMarkup) -> None:
    await safe_edit(query, text, parse_mode="HTML", reply_markup=keyboard)


async def community_action_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query.message is None or query.message.chat.type != "private" or update.effective_user is None:
        await query.answer("Open this feature in the bot's private chat.", show_alert=True)
        return
    service = context.bot_data.get("community_service")
    if service is None:
        await query.answer("Community services are not ready yet.", show_alert=True)
        return

    _, args = decode(query.data or "")
    action = args[0] if args else ""
    rest = args[1:]
    user_id = int(update.effective_user.id)
    await query.answer()

    if action == "daily":
        settings = await service.get_reward_settings()
        created, balance, day = await service.claim_daily(user_id)
        if not settings["daily_enabled"]:
            state = "Daily rewards are temporarily paused."
        elif created:
            state = f"Today's {settings['daily_reward']} credits have been added."
        else:
            state = "Today's daily reward has already been claimed."
        text = (
            f"<b>{sc('DAILY REWARD')}</b>\n"
            f"— {esc(day)}\n\n"
            f"{esc(state)}\n"
            f"Wallet balance: <b>{balance} credits</b>\n\n"
            "Credits cannot be transferred, purchased or cashed out."
        )
        keyboard = _back_keyboard([_button("🏆 MISSIONS", encode("community", "missions")), _button("💰 WALLET", encode("community", "wallet"))])
        await _edit(query, text, keyboard)
        return

    if action == "missions":
        statuses = await service.mission_status(user_id)
        lines = [f"<b>{sc('MISSIONS')}</b>", "Complete verified Bot activities to earn the configured credits.", ""]
        rows: list[list[InlineKeyboardButton]] = []
        for item in statuses:
            marker = (
                "PAUSED" if not item["enabled"] else
                "CLAIMED" if item["claimed"] else
                "READY" if item["eligible"] else "IN PROGRESS"
            )
            lines.append(
                f"<b>{esc(item['label'])}</b> — {item['reward']} credits\n"
                f"<i>{marker}</i>"
            )
            if item["enabled"] and item["eligible"] and not item["claimed"]:
                rows.append([_button(f"🎁 CLAIM {item['reward']} · {item['label'][:24]}", encode("community", "mission", item["key"]))])
        lines.extend(["", "Rewards are credited once per mission and cannot be traded or cashed out."])
        rows.append([_button("💰 WALLET", encode("community", "wallet"))])
        rows.append([_button("↩️ BACK TO MENU", encode("home"))])
        await _edit(query, "\n".join(lines), InlineKeyboardMarkup(rows))
        return

    if action == "mission" and rest:
        claimed, message, balance = await service.claim_mission(user_id, rest[0])
        text = (
            f"<b>{sc('MISSION UPDATE')}</b>\n\n{esc(message)}\n"
            f"Wallet balance: <b>{balance} credits</b>"
        )
        await _edit(
            query, text,
            _back_keyboard([_button("🏆 MISSIONS", encode("community", "missions")), _button("💰 WALLET", encode("community", "wallet"))]),
        )
        return

    if action == "referral":
        summary = await service.referral_summary(user_id)
        settings = await service.get_reward_settings()
        username = (getattr(context.bot, "username", None) or "").lstrip("@")
        if settings["referral_enabled"] and not username:
            await _edit(query, "Referral links are temporarily unavailable. Please retry later.", _back_keyboard())
            return
        referral_url = f"https://t.me/{username}?start=ref_{user_id}" if username else ""
        share_url = f"https://t.me/share/url?url={quote(referral_url, safe='')}" if referral_url else ""
        referral_info = (
            f"<code>{esc(referral_url)}</code>\n\n"
            if settings["referral_enabled"]
            else "New referral links are paused by the Owner.\n\n"
        )
        text = (
            f"<b>{sc('REFER AND EARN')}</b>\n\n"
            "Share your personal referral link. A reward is credited after the invited user completes their first approved giveaway entry.\n\n"
            f"Qualified referrals: <b>{summary['qualified']}</b>\n"
            f"Pending referrals: <b>{summary['pending']}</b>\n"
            f"Reward per qualified referral: <b>{settings['referral_reward']} credits</b>\n"
            f"New referral registration: <b>{'ON' if settings['referral_enabled'] else 'PAUSED'}</b>\n\n"
            f"{referral_info}"
            "No reward is given for self-referrals or duplicate referrals."
        )
        keyboard = (
            _back_keyboard([_url_button("🔗 SHARE REFERRAL LINK", share_url)])
            if settings["referral_enabled"] else _back_keyboard()
        )
        await _edit(query, text, keyboard)
        return

    if action == "referral_top":
        ranked = await service.referral_leaderboard(10)
        lines = [f"<b>{sc('REFERRAL LEADERBOARD')}</b>", "Qualified referrals only.", ""]
        if not ranked:
            lines.append("No qualified referrals yet.")
        for index, item in enumerate(ranked, 1):
            lines.append(f"<b>{index}.</b> {esc(item['name'])} — <b>{item['count']}</b>")
        await _edit(query, "\n".join(lines), _back_keyboard([_button("🔗 REFER AND EARN", encode("community", "referral"))]))
        return

    if action == "wallet":
        balance = await service.balance(user_id)
        history = await service.credit_history(user_id, 5)
        lines = [
            f"<b>{sc('COMMUNITY WALLET')}</b>",
            f"Available balance: <b>{balance} credits</b>",
            "",
            "Credits are non-transferable, cannot be purchased and have no cash value.",
            "They can only be used for an Owner-reviewed request for Premium time.",
            "",
            f"<b>{sc('RECENT ACTIVITY')}</b>",
        ]
        if not history:
            lines.append("No wallet activity yet.")
        for row in history:
            amount = int(row.data.get("amount", 0) or 0)
            sign = "+" if amount > 0 else ""
            lines.append(f"{sign}{amount} · {esc(row.data.get('description', 'Credit activity'))}")
        keyboard = _back_keyboard([
            _button("🎁 EARN CREDITS", encode("community", "missions")),
            _button("💎 REQUEST PREMIUM", encode("community", "request")),
            _button("📜 FULL HISTORY", encode("community", "history")),
        ])
        await _edit(query, "\n".join(lines), keyboard)
        return

    if action == "history":
        history = await service.credit_history(user_id, 15)
        lines = [f"<b>{sc('WALLET HISTORY')}</b>", ""]
        if not history:
            lines.append("No wallet activity yet.")
        for row in history:
            amount = int(row.data.get("amount", 0) or 0)
            stamp = int(float(row.data.get("created_at", 0) or 0))
            from datetime import datetime
            when = datetime.fromtimestamp(stamp, service.timezone).strftime("%d %b %Y") if stamp else "—"
            sign = "+" if amount > 0 else ""
            lines.append(f"<b>{sign}{amount}</b> · {esc(row.data.get('description', 'Credit activity'))} · {when}")
        await _edit(query, "\n".join(lines), _back_keyboard([_button("💰 WALLET", encode("community", "wallet"))]))
        return

    if action == "request":
        balance = await service.balance(user_id)
        settings = await service.get_reward_settings()
        conversion = settings["premium_credits_per_day"]
        max_days = settings["premium_max_days"]
        lines = [
            f"<b>{sc('REQUEST PREMIUM TIME')}</b>",
            f"Your balance: <b>{balance} credits</b>",
            f"Conversion: <b>{conversion} credits = 1 day</b>",
            f"Maximum request: {max_days} days.",
            "",
            "Your credits are deducted only if the main Owner approves. This does not use payments or checkout.",
        ]
        days = tuple(sorted({d for d in (1, 3, 7, 14, max_days) if 1 <= d <= max_days}))
        rows = []
        for count in days:
            cost = count * conversion
            rows.append([_button(f"💎 REQUEST {count} DAY(S) · {cost} CREDITS", encode("community", "request_day", str(count)))])
        rows.append([_button("💰 WALLET", encode("community", "wallet"))])
        rows.append([_button("↩️ BACK TO MENU", encode("home"))])
        await _edit(query, "\n".join(lines), InlineKeyboardMarkup(rows))
        return

    if action == "request_day" and rest:
        try:
            days = int(rest[0])
        except ValueError:
            await _edit(query, "Invalid Premium-time request.", _back_keyboard())
            return
        ok, message, request = await service.create_premium_request(user_id, days)
        if not ok:
            await _edit(query, esc(message), _back_keyboard([_button("💰 WALLET", encode("community", "wallet"))]))
            return
        owner_text = (
            f"<b>{sc('PREMIUM CREDIT REQUEST')}</b>\n\n"
            f"User ID: <code>{user_id}</code>\n"
            f"Requested time: <b>{days} day(s)</b>\n"
            f"Credits to debit on approval: <b>{int(request.data.get('credits', 0))}</b>\n"
            f"Request ID: <code>{esc(request.id)}</code>\n\n"
            "Only the main Owner can approve or reject this request."
        )
        try:
            await context.bot.send_message(
                chat_id=CONFIG.owner_id,
                text=owner_text,
                parse_mode="HTML",
                reply_markup=_request_review_keyboard(request.id),
            )
        except Exception:
            # Keep the request pending and visible in Owner Panel even when
            # the Owner has not opened the Bot DM yet.
            pass
        await _edit(
            query,
            f"<b>{sc('REQUEST SUBMITTED')}</b>\n\n{esc(message)}\n\n"
            "Your balance remains unchanged until the Owner's decision.",
            _back_keyboard([_button("💰 WALLET", encode("community", "wallet"))]),
        )
        return

    if action == "owner_info":
        text = (
            f"<b>{sc('ZEVIX VOTING PLATFORM')}</b>\n\n"
            "Giveaway creation, participant review, verified voting, channel tools and creator analytics.\n\n"
            "Official channel: <a href=\"https://t.me/growxchannel\">@growxchannel</a>\n"
            "Community rewards are optional and have no cash value."
        )
        await _edit(query, text, _back_keyboard())
        return

    if action == "miniapp_unavailable":
        await _edit(query, "Creator Studio is temporarily unavailable. Please use the Bot's native tools or retry later.", _back_keyboard())
        return

    await _edit(query, "This section is not available.", _back_keyboard())


async def community_credit_request_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query.message is None or query.message.chat.type != "private" or update.effective_user.id != CONFIG.owner_id:
        await query.answer("Only the main Owner can process Premium credit requests.", show_alert=True)
        return
    _, args = decode(query.data or "")
    if len(args) != 2 or args[0] not in {"approve", "reject"}:
        await query.answer("Invalid request action.", show_alert=True)
        return
    service = context.bot_data.get("community_service")
    premium = context.bot_data.get("premium_service")
    if service is None or premium is None:
        await query.answer("Community services are not ready.", show_alert=True)
        return
    await query.answer("Processing request…")
    approve = args[0] == "approve"
    ok, message = await service.process_premium_request(args[1], CONFIG.owner_id, approve, premium)
    await safe_edit(
        query,
        f"<b>{sc('PREMIUM CREDIT REQUEST')}</b>\n\n{esc(message)}",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup([[_button("👑 OWNER PANEL", "owner_panel")]]),
    )
    request = await service.records.get(args[1])
    if request is not None:
        try:
            await context.bot.send_message(
                chat_id=int(request.data.get("user_id", 0)),
                text=(
                    "Your Premium-time request was approved. The requested days have been activated."
                    if approve and ok else
                    "Your Premium-time request was rejected."
                    if not approve and ok else
                    "Your Premium-time request could not be completed. Please contact the main Owner."
                ),
            )
        except Exception:
            pass


async def owner_credit_requests_panel(message, context: ContextTypes.DEFAULT_TYPE) -> None:
    if int(context.bot_data.get("owner_id", 0)) != CONFIG.owner_id:
        await message.reply_text("Owner access only.")
        return
    service = context.bot_data.get("community_service")
    if service is None:
        await message.reply_text("Community services are not ready.")
        return
    requests = await service.pending_premium_requests(15)
    if not requests:
        await message.reply_text(
            f"<b>{sc('PREMIUM CREDIT REQUESTS')}</b>\n\nNo pending requests.",
            parse_mode="HTML",
        )
        return
    lines = [f"<b>{sc('PREMIUM CREDIT REQUESTS')}</b>", ""]
    rows = []
    for request in requests:
        uid = int(request.data.get("user_id", 0))
        days = int(request.data.get("days", 0))
        credits = int(request.data.get("credits", 0))
        lines.append(f"User <code>{uid}</code> · {days} day(s) · {credits} credits · <code>{esc(request.id)}</code>")
        rows.append([
            _button(f"✅ APPROVE {uid}", encode("community_req", "approve", request.id)),
            _button("❌ REJECT", encode("community_req", "reject", request.id)),
        ])
    await message.reply_text("\n".join(lines), parse_mode="HTML", reply_markup=InlineKeyboardMarkup(rows))

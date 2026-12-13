"""Central Telegram copy and formatting helpers.

All user-supplied text is HTML-escaped before insertion into Telegram HTML.
"""
from __future__ import annotations
import html
import math
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

BOT_USERNAME: str | None = None
USER_LOOKUP_PAGE_SIZE = 8


def set_bot_username(username: str | None) -> None:
    global BOT_USERNAME
    BOT_USERNAME = username


def esc(value) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def heading(icon: str, title: str) -> str:
    return f"{icon} <b>{esc(title.upper())}</b>"


def fmt_time(timestamp: float | int | None, tz: str = "Asia/Kolkata") -> str:
    if timestamp is None:
        return "—"
    try:
        dt = datetime.fromtimestamp(float(timestamp), ZoneInfo(tz))
        return dt.strftime("%d %b %Y · %I:%M %p")
    except Exception:
        return "—"


def fmt_time_exact(timestamp: float | int | None, tz: str = "Asia/Kolkata") -> str:
    if timestamp is None:
        return "—"
    try:
        dt = datetime.fromtimestamp(float(timestamp), ZoneInfo(tz))
        return dt.strftime("%Y-%m-%d %H:%M:%S %Z")
    except Exception:
        return "—"


def home_menu_text(name: str) -> str:
    return (
        f"👋 <b>WELCOME TO ZEVIX, {esc(name).upper()}</b>\n"
        "Your voting and giveaway workspace.\n\n"
        "<blockquote>🎁 Create and manage campaigns\n"
        "🗳 Bot-confirmed voting\n"
        "🛡 Moderation and transparent results\n"
        "📊 Campaign insights and history</blockquote>\n\n"
        "Choose an option below."
    )


def home_menu_welcome_text(name: str) -> str:
    return home_menu_text(name)


def premium_status_text(active: bool, plan_id=None, started_at=None, expires_at=None) -> str:
    if not active:
        return "💎 <b>PREMIUM</b>\nStatus: Free"
    return (
        "💎 <b>PREMIUM</b>\n"
        "Status: Active\n"
        f"Plan: {esc(plan_id or 'Premium')}\n"
        f"Started: {fmt_time(started_at)}\n"
        f"Expires: {fmt_time(expires_at)}"
    )


def premium_required_text(feature: str) -> str:
    return f"💎 <b>PREMIUM FEATURE</b>\n\n{esc(feature)} is available to active Premium creators."


def premium_checkout_text(name: str, price: int, days: int, provider: str, instructions: str) -> str:
    return (
        "💎 <b>PREMIUM CHECKOUT</b>\n\n"
        f"Plan: <b>{esc(name)}</b>\nPrice: <b>₹{int(price)}</b>\nDuration: {int(days)} days\n"
        f"Payment method: {esc(provider)}\n\n{esc(instructions)}"
    )


def premium_payment_done_prompt() -> str:
    return "📸 Send a clear payment screenshot as a photo. Your plan is activated only after an authorized Payment Admin verifies it."


def premium_plans_header() -> str:
    return "💎 <b>AVAILABLE PREMIUM PLANS</b>\n\nChoose a plan below."


def premium_command_list_text(active: bool) -> str:
    if not active:
        return "Premium features are currently unavailable."
    return "Premium tools: /dashboard, /export, /votingdetails"


def channels_menu_text(channels, active_id=None) -> str:
    lines = ["📡 <b>MY CHANNELS</b>\n"]
    if not channels:
        lines.append("No connected channels yet. Add a channel to create a giveaway.")
    for channel in channels:
        active = "  ✅ ACTIVE" if channel.id == active_id else ""
        title = channel.data.get("title", channel.data.get("chat_id", "Channel"))
        username = channel.data.get("username")
        suffix = f" · @{esc(username)}" if username else ""
        lines.append(f"• <b>{esc(title)}</b>{suffix}{active}")
    return "\n".join(lines)


def add_channel_prompt_text() -> str:
    return "📡 <b>CONNECT A CHANNEL</b>\n\nSend a public @username or private channel numeric chat ID. The bot and you must have the required channel permissions."


def host_requires_channel_text() -> str:
    return "🎁 <b>CONNECT A HOSTING CHANNEL FIRST</b>\n\nConnect a channel that you administer and where this bot has permission to post."


def host_pick_channel_text() -> str:
    return "🎁 <b>CHOOSE THE HOSTING CHANNEL</b>\n\nSelect the channel where this giveaway's contestant cards will be published."


def host_pick_join_channel_text(title: str) -> str:
    return f"🎁 Hosting channel: <b>{esc(title)}</b>\n\nChoose the membership/join-gate channel, or use the same channel."


def channel_error_text(code: str, detail: str = "") -> str:
    messages = {
        "invalid_input": "Please send a valid public @username or private numeric chat ID.",
        "not_found": "Telegram could not resolve this channel. Check the username/ID and try again.",
        "not_a_channel": "That chat is not a Telegram channel.",
        "requester_not_admin": "You must be an administrator of the channel to connect it.",
        "bot_absent": "Add this bot to the channel, then try again.",
        "bot_not_admin": "Promote this bot to channel administrator, then retry.",
        "missing_permissions": "The bot is missing required posting/edit permissions.",
        "already_connected_self": "This channel is already connected to your account.",
        "not_found": "Channel not found or you no longer have permission to manage it.",
    }
    return f"⚠️ <b>CHANNEL NOT CONNECTED</b>\n\n{messages.get(code, 'Could not connect this channel.')}"


def channel_connected_text(title: str) -> str:
    return f"✅ <b>CHANNEL CONNECTED</b>\n\n{esc(title)} is ready to use."


def access_denied_text() -> str:
    return "⛔ <b>ACCESS DENIED</b>\n\nThis channel does not belong to your account or your Telegram admin rights are no longer valid."


def remove_channel_confirm_text(title: str) -> str:
    return f"🗑 <b>DISCONNECT CHANNEL?</b>\n\nDisconnect <b>{esc(title)}</b>? Existing published posts are not deleted."


def channel_removed_text(title: str) -> str:
    return f"✅ Disconnected <b>{esc(title)}</b>."


def participant_card(name: str, telegram_id: int | None, votes: int = 0, disqualified: bool = False) -> str:
    label = "🚫 DISQUALIFIED" if disqualified else "🎟 CONTESTANT"
    safe_name = esc(name)
    if disqualified:
        safe_name = f"<s>{safe_name}</s>"
    return (
        f"<b>{label}</b>\n"
        f"👤 <b>Name:</b> {safe_name}\n"
        f"🆔 <b>Entry:</b> <code>{esc(str(telegram_id) if telegram_id is not None else '—')}</code>\n"
        f"❤️ <b>Votes:</b> {int(votes)}"
    )


def giveaway_membership_gate_text() -> str:
    return "🔒 <b>JOIN REQUIRED CHANNELS</b>\n\nJoin every required channel below, then return and tap Check Membership."


def dashboard_text(title: str, stats: dict) -> str:
    return (
        f"📊 <b>{esc(title or 'GIVEAWAY DASHBOARD')}</b>\n\n"
        f"👥 Participants: <b>{stats.get('participants', 0)}</b>\n"
        f"✅ Approved: <b>{stats.get('approved', 0)}</b>\n"
        f"🛡 Pending review: <b>{stats.get('pending_review', 0)}</b>\n"
        f"❌ Rejected: <b>{stats.get('rejected', 0)}</b>\n"
        f"🗳 Valid votes: <b>{stats.get('valid_votes', 0)}</b>\n"
        f"➕ Manual votes: <b>{stats.get('manual_votes', 0)}</b>\n"
        f"↘ Deducted: <b>{stats.get('deducted_votes', 0)}</b>\n"
        f"↗ Restored: <b>{stats.get('restored_votes', 0)}</b>"
    )


def leaderboard_header(premium: bool = False) -> str:
    tier = "PREMIUM" if premium else "PUBLIC"
    return f"🏆 <b>{tier} LEADERBOARD</b>"


def voting_details_text(title: str, rows: list[dict], page: int = 1, total_pages: int = 1) -> str:
    start = max(0, (page - 1) * 8)
    selected = rows[start:start + 8]
    lines = [f"🧾 <b>VOTING DETAILS — {esc(title)}</b>", f"Page {page}/{total_pages}\n"]
    for row in selected:
        lines.append(
            f"• {fmt_time_exact(row.get('at'))} · {esc(row.get('kind'))}\n"
            f"  Voter: <code>{esc(row.get('voter_id'))}</code> · "
            f"Entry: <b>{esc(row.get('voted_for'))}</b> · Amount: {row.get('amount', 0)} · {esc(row.get('status'))}"
        )
    if not selected:
        lines.append("No voting events yet.")
    return "\n".join(lines)


def payment_verification_card_text(user_id: int, plan_name: str | None, amount_inr: int, reference: str, created_at: float) -> str:
    return (
        "💳 <b>PAYMENT VERIFICATION</b>\n\n"
        f"User: <code>{int(user_id)}</code>\nPlan: <b>{esc(plan_name or 'Premium')}</b>\n"
        f"Amount: <b>₹{int(amount_inr)}</b>\nReference: <code>{esc(reference)}</code>\n"
        f"Submitted: {fmt_time(created_at)}"
    )


def spoiler_mask(value: str) -> str:
    return f"<tg-spoiler>{esc(value)}</tg-spoiler>"


def owner_overview_text(stats: dict) -> str:
    return (
        "👑 <b>OWNER OVERVIEW</b>\n\n"
        f"Giveaways: {stats.get('total_giveaways', 0)}\n"
        f"Active giveaways: {stats.get('active_giveaways', 0)}\n"
        f"Premium accounts: {stats.get('premium_accounts', 0)}\n"
        f"Pending payments: {stats.get('pending_payments', 0)}\n"
        f"Approved payments: {stats.get('approved_payments', 0)}"
    )


def user_not_found_text(user_id: int) -> str:
    return f"🔎 No voter history found for <code>{int(user_id)}</code>."


def invalid_user_id_text() -> str:
    return "❌ Enter a valid positive numeric Telegram user ID."


def user_voting_details_text(profile: dict, page: int, total_pages: int) -> str:
    lines = [
        "🔎 <b>VOTER PROFILE</b>\n",
        f"Telegram ID: <code>{int(profile['telegram_id'])}</code>",
        f"Username: @{esc(profile.get('username') or '—')}",
        f"Total votes: <b>{profile.get('total_votes', 0)}</b>",
        f"Valid votes: <b>{profile.get('valid_votes', 0)}</b>",
        f"\nHistory · page {page}/{total_pages}",
    ]
    start = (page - 1) * USER_LOOKUP_PAGE_SIZE
    for row in profile.get("history", [])[start:start + USER_LOOKUP_PAGE_SIZE]:
        lines.append(
            f"• {fmt_time(row.get('created_at'))} · <b>{esc(row.get('giveaway_title'))}</b>\n"
            f"  Entry: {esc(row.get('participant_name'))} · {esc(row.get('status'))}"
        )
    if not profile.get("history"):
        lines.append("No vote history.")
    return "\n".join(lines)

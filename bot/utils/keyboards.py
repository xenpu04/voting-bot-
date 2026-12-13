"""Inline/reply keyboard builders for every active Bot handler."""
from __future__ import annotations
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup, KeyboardButton
from security.callbacks import encode


def home_menu(webapp_url: str = "") -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton("🎁 Giveaways", callback_data="giveaways"), InlineKeyboardButton("💎 Premium", callback_data="premium")],
        [InlineKeyboardButton("👤 Profile", callback_data="profile"), InlineKeyboardButton("📡 Channels", callback_data="channels")],
    ]
    if webapp_url:
        from telegram import WebAppInfo
        rows.insert(0, [InlineKeyboardButton("Open Creator Mini App", web_app=WebAppInfo(url=webapp_url))])
    return InlineKeyboardMarkup(rows)


def welcome_banner_menu(webapp_url: str = "") -> InlineKeyboardMarkup:
    return home_menu(webapp_url)


def back_home() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("⌂ Home", callback_data="home")]])


def giveaways_submenu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🎁 Create", callback_data="gw_create"), InlineKeyboardButton("🗂 Manage", callback_data="gw_manage")],
        [InlineKeyboardButton("⌂ Home", callback_data="home")],
    ])


def membership_gate_keyboard(join_url: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Join Channel", url=join_url)],
        [InlineKeyboardButton("I Joined · Check Membership", callback_data="check_membership")],
    ])


def channels_menu_keyboard(channels, active_id=None) -> InlineKeyboardMarkup:
    rows = []
    for channel in channels[:20]:
        title = str(channel.data.get("title") or "Channel")[:24]
        prefix = "✓ " if channel.id == active_id else ""
        rows.append([
            InlineKeyboardButton(prefix + title, callback_data=encode("ch_select", channel.id)),
            InlineKeyboardButton("×", callback_data=encode("ch_remove", channel.id)),
        ])
    rows.append([InlineKeyboardButton("＋ Add Channel", callback_data="ch_add")])
    rows.append([InlineKeyboardButton("⌂ Home", callback_data="home")])
    return InlineKeyboardMarkup(rows)


def add_channel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("Cancel", callback_data="channels")]])


def channel_error_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Try Again", callback_data="ch_add")],
        [InlineKeyboardButton("My Channels", callback_data="channels")],
    ])


def channel_connected_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("My Channels", callback_data="channels")]])


def access_denied_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("My Channels", callback_data="channels")]])


def remove_channel_confirm_keyboard(channel_record_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("Disconnect", callback_data=encode("ch_remove_confirm", channel_record_id)),
        InlineKeyboardButton("Cancel", callback_data="channels"),
    ]])


def host_channel_picker_keyboard(channels, active_id=None) -> InlineKeyboardMarkup:
    rows = []
    for channel in channels[:20]:
        label = str(channel.data.get("title", "Channel"))[:32]
        if channel.id == active_id:
            label = "✓ " + label
        rows.append([InlineKeyboardButton(label, callback_data=encode("gw_host_pick", channel.id))])
    rows.append([InlineKeyboardButton("＋ Connect Channel", callback_data="ch_add")])
    rows.append([InlineKeyboardButton("Cancel", callback_data="gw_cancel")])
    return InlineKeyboardMarkup(rows)


def join_channel_picker_keyboard(channels) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton("Same as hosting channel", callback_data="gw_join_same")]]
    rows.extend([[InlineKeyboardButton(str(c.data.get("title", "Channel"))[:32], callback_data=encode("gw_join_pick", c.id))] for c in channels[:20]])
    rows.append([InlineKeyboardButton("Cancel", callback_data="gw_cancel")])
    return InlineKeyboardMarkup(rows)


def multi_vote_mode_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Multi ON · one per contestant", callback_data="gw_multi:on")],
        [InlineKeyboardButton("Multi OFF · one total vote", callback_data="gw_multi:off")],
        [InlineKeyboardButton("Cancel", callback_data="gw_cancel")],
    ])


def share_giveaway_keyboard(url: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Share Giveaway Link", url=url)],
        [InlineKeyboardButton("My Giveaways", callback_data="gw_manage")],
    ])


def vote_button(giveaway_id: str, participant_id: str, votes: int = 0, bot_username: str | None = None) -> InlineKeyboardMarkup:
    username = (bot_username or "").lstrip("@")
    if not username:
        from utils.formatting import BOT_USERNAME
        username = (BOT_USERNAME or "").lstrip("@")
    if username:
        url = f"https://t.me/{username}?start=vote_{participant_id}"
        return InlineKeyboardMarkup([[InlineKeyboardButton(f"Vote · {int(votes)}", url=url)]])
    return InlineKeyboardMarkup([[InlineKeyboardButton(f"Vote · {int(votes)}", callback_data=encode("vote", participant_id))]])


def vote_confirmation_keyboard(participant_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Confirm Vote", callback_data=encode("vote_confirm", participant_id))],
        [InlineKeyboardButton("Cancel", callback_data="home")],
    ])


def disqualified_vote_button(giveaway_id: str, participant_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("🚫 Disqualified", callback_data="h_disq_noop")]])


def giveaway_membership_gate_keyboard(giveaway_id: str, targets: list[tuple[str, str | None]]) -> InlineKeyboardMarkup:
    rows = []
    for ref, url in targets[:5]:
        if url:
            rows.append([InlineKeyboardButton("Join required channel", url=url)])
    rows.append([InlineKeyboardButton("✅ Check Membership", callback_data=encode("check_giveaway_membership", giveaway_id))])
    return InlineKeyboardMarkup(rows)


def review_buttons(participant_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("✓ APPROVE", callback_data=encode("review_ok", participant_id)),
        InlineKeyboardButton("✕ REJECT", callback_data=encode("review_no", participant_id)),
    ]])


def photo_review_buttons(review_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("✓ APPROVE PHOTO", callback_data=encode("photo_ok", review_id)),
        InlineKeyboardButton("✕ REJECT PHOTO", callback_data=encode("photo_no", review_id)),
    ]])


def resubmit_keyboard(giveaway_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("Submit Again", callback_data=encode("resubmit", giveaway_id))]])


def host_dashboard(giveaway_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Participants", callback_data=encode("h_participants", giveaway_id)), InlineKeyboardButton("Votes", callback_data=encode("h_votes", giveaway_id))],
        [InlineKeyboardButton("Leaderboard", callback_data=encode("h_leaderboard", giveaway_id)), InlineKeyboardButton("Reviews", callback_data=encode("h_reviews", giveaway_id))],
        [InlineKeyboardButton("Analytics", callback_data=encode("h_analytics", giveaway_id)), InlineKeyboardButton("Disqualify", callback_data=encode("h_disq", giveaway_id))],
        [InlineKeyboardButton("Undo manual vote", callback_data=encode("h_undo", giveaway_id))],
        [InlineKeyboardButton("End Giveaway", callback_data=encode("h_end", giveaway_id))],
    ])


def tie_break_picker(giveaway_id: str, participant_ids: list[str], names: dict[str, str], selected: set | None = None) -> InlineKeyboardMarkup:
    selected = selected or set()
    rows = []
    for participant_id in participant_ids[:20]:
        mark = "☑" if participant_id in selected else "☐"
        rows.append([InlineKeyboardButton(f"{mark} {names.get(participant_id, participant_id)[:28]}", callback_data=encode("tiepick", giveaway_id, participant_id))])
    rows.append([InlineKeyboardButton("Confirm Winners", callback_data=encode("tieconfirm", giveaway_id))])
    return InlineKeyboardMarkup(rows)


def end_giveaway_confirm_keyboard(giveaway_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("End Giveaway", callback_data=encode("h_endconfirm", giveaway_id)),
        InlineKeyboardButton("Cancel", callback_data=encode("h_endcancel", giveaway_id)),
    ]])


def disqualify_menu_keyboard(giveaway_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Disqualify", callback_data=encode("h_disq_start", giveaway_id))],
        [InlineKeyboardButton("Undo Disqualification", callback_data=encode("h_undisq_start", giveaway_id))],
        [InlineKeyboardButton("Back", callback_data=encode("h_analytics", giveaway_id))],
    ])


def premium_required_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("Plans", callback_data="premium")], [InlineKeyboardButton("Home", callback_data="home")]])


def plan_list(plans) -> InlineKeyboardMarkup:
    rows = []
    for plan in plans[:20]:
        rows.append([InlineKeyboardButton(
            f"{plan.data.get('name', plan.data.get('plan_id'))} · ₹{plan.data.get('price_inr')}",
            callback_data=encode("plan", plan.id),
        )])
    rows.append([InlineKeyboardButton("Home", callback_data="home")])
    return InlineKeyboardMarkup(rows)


def confirm_cancel(prefix: str, item_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("💳 Payment Done", callback_data=encode("premium_done", item_id))],
        [InlineKeyboardButton("Cancel", callback_data="home")],
    ])


def payment_review_buttons(payment_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("View", callback_data=encode("pay_view", payment_id)),
        InlineKeyboardButton("Approve", callback_data=encode("pay_ok", payment_id)),
        InlineKeyboardButton("Reject", callback_data=encode("pay_no", payment_id)),
    ]])


def participant_picker(participants, giveaway_id: str, prefix: str) -> InlineKeyboardMarkup:
    rows = []
    action = prefix.removeprefix("pp_")
    for p in participants[:30]:
        label = str(p.data.get("name", "Participant"))[:28]
        rows.append([InlineKeyboardButton(label, callback_data=encode(f"pp_{action}", giveaway_id, p.id))])
    rows.append([InlineKeyboardButton("Cancel", callback_data=encode("pg_dash", giveaway_id))])
    return InlineKeyboardMarkup(rows)


def giveaway_picker(giveaways, prefix: str) -> InlineKeyboardMarkup:
    rows = []
    for giveaway in giveaways[:20]:
        title = str(giveaway.data.get("title", "Giveaway"))[:32]
        rows.append([InlineKeyboardButton(title, callback_data=encode(prefix, giveaway.id))])
    rows.append([InlineKeyboardButton("Home", callback_data="home")])
    return InlineKeyboardMarkup(rows)


def user_lookup_start_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("Cancel", callback_data="home")]])


def user_voting_details_keyboard(user_id: int, page: int, total_pages: int) -> InlineKeyboardMarkup:
    rows = []
    nav = []
    if page > 1:
        nav.append(InlineKeyboardButton("← Prev", callback_data=encode("av_uvpage", user_id, page - 1)))
    if page < total_pages:
        nav.append(InlineKeyboardButton("Next →", callback_data=encode("av_uvpage", user_id, page + 1)))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton("Home", callback_data="home")])
    return InlineKeyboardMarkup(rows)


def discoverability_mode_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Public in Creator Discover · ON", callback_data="gw_discover:on")],
        [InlineKeyboardButton("Private · OFF", callback_data="gw_discover:off")],
        [InlineKeyboardButton("Cancel", callback_data="gw_cancel")],
    ])


def vote_membership_gate_keyboard(giveaway_id: str, targets: list[tuple[str, str | None]]) -> InlineKeyboardMarkup:
    rows = []
    for ref, url in targets[:5]:
        if url:
            rows.append([InlineKeyboardButton("Join required channel", url=url)])
    rows.append([InlineKeyboardButton("✅ I Joined · Recheck", callback_data=encode("check_vote_membership", giveaway_id))])
    return InlineKeyboardMarkup(rows)

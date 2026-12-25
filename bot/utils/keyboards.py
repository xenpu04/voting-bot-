"""
utils/keyboards.py
Reusable inline keyboards with REAL per-button colors.

Telegram Bot API 9.4 (Feb 2026) added a genuine `style` field to
InlineKeyboardButton: 'primary' (blue), 'success' (green), 'danger' (red).
This is not a theme trick or a workaround — it's bot-controlled color,
confirmed working with python-telegram-bot >= 22.7 (see requirements.txt).
Older Telegram clients that don't yet support this field simply ignore it
and fall back to the standard button look, so this degrades safely.

Color convention:
  Ordinary navigation follows the user's Telegram theme instead of forcing
  every button blue. SUCCESS and DANGER are reserved for semantically matching
  actions. Exact colors can still vary by Telegram client and theme.

Button LABEL TEXT uses the ZEVIX signature typeface from utils.small_caps.sc()
(real Unicode code points, not a Telegram client-font setting), with or without
custom emoji support.
"""
from __future__ import annotations
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from security.callbacks import encode
from utils.small_caps import sc
from utils.premium_emoji import icon_id_for

PRIMARY = None        # ordinary navigation follows the Telegram client theme
SUCCESS = "success"   # positive action, where supported by the client
DANGER = "danger"     # destructive action, where supported by the client


def _btn(label: str, callback_data: str, style: str | None = None) -> InlineKeyboardButton:
    """
    Builds a button with the premium Unicode font, real button `style`
    color (Bot API 9.4+ / python-telegram-bot >= 22.7), and — when a
    matching custom emoji is configured (see utils/premium_emoji.py) — a
    premium animated emoji icon in front of the label via
    `icon_custom_emoji_id` (same Bot API version).

    When an icon_custom_emoji_id IS applied, the plain Unicode emoji is
    stripped off the front of the label text first. Telegram renders the
    icon in the same spot a leading emoji would occupy, so leaving the
    plain emoji in the text as well showed it TWICE — once as the custom
    icon, once as ordinary text right after it. Only one now shows.

    Both `style` and `icon_custom_emoji_id` are optional kwargs on an
    older library version raises TypeError — rather than crashing every
    single keyboard in the app (which would break literally everything,
    including /start), each falls back automatically. Colors and icons
    are a visual enhancement; the bot must keep working without them.
    """
    icon_id = icon_id_for(label)
    label_text = label.split(" ", 1)[1] if icon_id and " " in label else label
    text = sc(label_text)
    kwargs = {"callback_data": callback_data}
    if style:
        kwargs["style"] = style
    if icon_id:
        kwargs["icon_custom_emoji_id"] = icon_id
    try:
        return InlineKeyboardButton(text, **kwargs)
    except TypeError:
        # Retry dropping icon_custom_emoji_id first, then style, so we
        # degrade gracefully instead of losing the button entirely. If
        # the icon gets dropped here, put the plain emoji back so the
        # button isn't left with no emoji at all.
        kwargs.pop("icon_custom_emoji_id", None)
        text = sc(label)
        try:
            return InlineKeyboardButton(text, **kwargs)
        except TypeError:
            return InlineKeyboardButton(text, callback_data=callback_data)


def _url_btn(label: str, url: str, style: str | None = None) -> InlineKeyboardButton:
    icon_id = icon_id_for(label)
    label_text = label.split(" ", 1)[1] if icon_id and " " in label else label
    text = sc(label_text)
    kwargs = {"url": url}
    if style:
        kwargs["style"] = style
    if icon_id:
        kwargs["icon_custom_emoji_id"] = icon_id
    try:
        return InlineKeyboardButton(text, **kwargs)
    except TypeError:
        kwargs.pop("icon_custom_emoji_id", None)
        text = sc(label)
        try:
            return InlineKeyboardButton(text, **kwargs)
        except TypeError:
            return InlineKeyboardButton(text, url=url)


def _mini_app_button(label: str, webapp_url: str, page: str) -> InlineKeyboardButton:
    from urllib.parse import quote
    separator = "&" if "?" in webapp_url else "?"
    url = f"{webapp_url}{separator}page={quote(page, safe='')}"
    return InlineKeyboardButton(sc(label), web_app=WebAppInfo(url=url))


def _plain_menu_btn(label: str, callback_data: str, style: str | None = None) -> InlineKeyboardButton:
    """Small-caps home-menu button without decorative custom-emoji dependencies."""
    kwargs = {"callback_data": callback_data}
    if style:
        kwargs["style"] = style
    try:
        return InlineKeyboardButton(sc(label), **kwargs)
    except TypeError:
        return InlineKeyboardButton(sc(label), callback_data=callback_data)


def _plain_menu_url_btn(label: str, url: str, style: str | None = None) -> InlineKeyboardButton:
    """Text-only URL button for the public home menu."""
    kwargs = {"url": url}
    if style:
        kwargs["style"] = style
    try:
        return InlineKeyboardButton(sc(label), **kwargs)
    except TypeError:
        return InlineKeyboardButton(sc(label), url=url)


def _webapp_btn(label: str, url: str) -> InlineKeyboardButton:
    """Creator Studio button with the same premium icon fallback as other buttons."""
    icon_id = icon_id_for(label)
    label_text = label.split(" ", 1)[1] if icon_id and " " in label else label
    kwargs = {"web_app": WebAppInfo(url=url)}
    if icon_id:
        kwargs["icon_custom_emoji_id"] = icon_id
    try:
        return InlineKeyboardButton(sc(label_text), **kwargs)
    except TypeError:
        kwargs.pop("icon_custom_emoji_id", None)
        return InlineKeyboardButton(sc(label), **kwargs)


def home_menu(webapp_url: str | None = None, *, is_owner: bool = False) -> InlineKeyboardMarkup:
    """Public Bot actions with one unified Creator Studio entry point."""
    has_app = bool(webapp_url and webapp_url.startswith("https://"))

    # Every visible action uses a mapped premium emoji where Telegram and
    # the Owner's Premium entitlement allow it; _btn/_url_btn retain plain
    # Unicode fallbacks so navigation never depends on premium support.
    rows = [
        [_btn("🎁 GIVEAWAYS", encode("giveaways"), PRIMARY)],
        [_btn("🔗 CHANNELS", encode("channels"), PRIMARY),
         _btn("⚙️ CONNECT", encode("ch_add"), PRIMARY)],
        [_btn("📅 DAILY REWARDS", encode("community", "daily"), PRIMARY),
         _btn("🏆 MISSIONS", encode("community", "missions"), PRIMARY)],
        [_btn("💎 EARN PREM CREDIT", encode("community", "missions"), PRIMARY),
         _btn("🔁 REFER & EARN", encode("community", "referral"), PRIMARY)],
        [_btn("📈 REFERRAL TOP", encode("community", "referral_top"), PRIMARY),
         _btn("💰 WALLET", encode("community", "wallet"), PRIMARY)],
        [_btn("💎 PREMIUM CREDIT REQUEST", encode("community", "request"), PRIMARY)],
        [_url_btn("📢 OFFICIAL CHANNEL", "https://t.me/growxchannel", SUCCESS),
         _btn("👑 OWNER INFO", encode("community", "owner_info"), PRIMARY)],
        [_btn("📝 COMPLAINT BOX", encode("complaint", "start"), PRIMARY)],
    ]

    # One clean entry point opens Creator Studio. Events, Plans, Profile,
    # Promo Codes, History, Requests and Features remain available inside it.
    if has_app:
        rows.append([_webapp_btn("🚀 OPEN MINI APP", webapp_url)])
    else:
        rows.append([_btn("🚀 OPEN MINI APP", encode("community", "miniapp_unavailable"), PRIMARY)])
    if is_owner:
        rows.append([_btn("👑 OWNER PANEL", "owner_panel", PRIMARY)])
    return InlineKeyboardMarkup(rows)

def welcome_banner_menu(webapp_url: str | None = None, *, is_owner: bool = False) -> InlineKeyboardMarkup:
    """A configured welcome banner uses the same complete menu as text /start."""
    return home_menu(webapp_url, is_owner=is_owner)



def membership_gate_keyboard(join_url: str) -> InlineKeyboardMarkup:
    """Shown until the user is verified as a member of the required channel."""
    return InlineKeyboardMarkup([
        [_url_btn("📢 Join Our Channel", join_url, SUCCESS)],
        [_btn("✅ I've Joined", encode("check_membership"), PRIMARY)],
    ])


def giveaway_announcement_keyboard(join_url: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[_url_btn("🗳 Enter & Vote", join_url, SUCCESS)]])


def owner_panel_keyboard() -> InlineKeyboardMarkup:
    """Compact Owner dashboard with one entry per control domain."""
    rows = [
        [_btn("📊 Overview", "owner_panel:overview", PRIMARY), _btn("🗄 Storage", "owner_panel:storage", PRIMARY)],
        [_btn("👥 Users & Premium", "owner_panel:users", PRIMARY), _btn("🛡 Moderation", "owner_panel:moderation", PRIMARY)],
        [_btn("🤖 AI & Filters", "owner_panel:ai_filter", PRIMARY), _btn("🎁 Rewards", "owner_panel:rewards", PRIMARY)],
        [_btn("👑 Admin Roles", "owner_panel:bot_admins", PRIMARY), _btn("💰 Transactions", "owner_panel:transactions", PRIMARY)],
        [_btn("📈 Analytics", "owner_panel:analytics", PRIMARY), _btn("🧭 Voter Lookup", "owner_panel:voters", PRIMARY)],
        [_btn("📡 Live Giveaway Channels", "owner_panel:giveaway_channels", PRIMARY)],
        [_btn("👋 Join Welcome DM", "owner_panel:join_welcome_dm", PRIMARY)],
        [_btn("🧰 Operations", "owner_panel:operations", PRIMARY), _btn("📜 Audit & Security", "owner_panel:audit_security", PRIMARY)],
        [_btn("💠 Credit Requests", "owner_panel:credit_requests", PRIMARY), _btn("🌟 Premium Emoji", "owner_panel:premiumemoji", PRIMARY)],
        [_btn("📢 Broadcast", "owner_panel:broadcast", PRIMARY), _btn("🖼 Welcome Banner", "owner_panel:banner", PRIMARY)],
        [_btn("🏠 Back to Menu", encode("home"), PRIMARY)],
    ]
    return InlineKeyboardMarkup(rows)


def giveaways_submenu() -> InlineKeyboardMarkup:
    rows = [
        [_btn("🎁 New Giveaway", encode("gw_create"), SUCCESS)],
        [_btn("🗂 My Giveaways", encode("gw_manage"), PRIMARY)],
        [_btn("👤 My Participation", encode("my_participation"), PRIMARY)],
        [_btn("🏠 Back to Menu", encode("home"))],
    ]
    return InlineKeyboardMarkup(rows)


def participant_entries_keyboard(entries, page: int, total_pages: int) -> InlineKeyboardMarkup:
    rows = []
    for entry in entries:
        title = str(entry.get("giveaway_title") or "Giveaway")[:32]
        name = str(entry.get("participant_name") or "Your entry")[:20]
        rows.append([_btn(
            f"🎁 {title} · {name}",
            encode("p_lb", entry["participant_id"], "1"),
            PRIMARY,
        )])
    nav = []
    if page > 1:
        nav.append(_btn("← Previous", encode("p_entries", str(page - 1)), PRIMARY))
    if page < total_pages:
        nav.append(_btn("Next →", encode("p_entries", str(page + 1)), PRIMARY))
    if nav:
        rows.append(nav)
    rows.append([_btn("🏠 Back to Menu", encode("home"), PRIMARY)])
    return InlineKeyboardMarkup(rows)


def participant_leaderboard_keyboard(
    own_participant_id: str, ranked, page: int, total_pages: int
) -> InlineKeyboardMarkup:
    rows = []
    page_size = 10
    start = (page - 1) * page_size
    for participant in ranked[start:start + page_size]:
        name = str(participant.data.get("name") or "Contestant")[:36]
        rows.append([_btn(
            f"👥 Voters · {name}",
            encode("p_voters", own_participant_id, participant.id, "1"),
            PRIMARY,
        )])
    nav = []
    if page > 1:
        nav.append(_btn("← Previous", encode("p_lb", own_participant_id, str(page - 1)), PRIMARY))
    if page < total_pages:
        nav.append(_btn("Next →", encode("p_lb", own_participant_id, str(page + 1)), PRIMARY))
    if nav:
        rows.append(nav)
    rows.append([_btn("↩️ My Participation", encode("p_entries", "1"), PRIMARY)])
    return InlineKeyboardMarkup(rows)


def participant_voters_keyboard(
    own_participant_id: str, target_participant_id: str, page: int, total_pages: int
) -> InlineKeyboardMarkup:
    rows = []
    nav = []
    if page > 1:
        nav.append(_btn(
            "← Previous",
            encode("p_voters", own_participant_id, target_participant_id, str(page - 1)),
            PRIMARY,
        ))
    if page < total_pages:
        nav.append(_btn(
            "Next →",
            encode("p_voters", own_participant_id, target_participant_id, str(page + 1)),
            PRIMARY,
        ))
    if nav:
        rows.append(nav)
    rows.append([_btn("↩️ Back to Leaderboard", encode("p_lb", own_participant_id, "1"), PRIMARY)])
    rows.append([_btn("🏠 Back to Menu", encode("home"), PRIMARY)])
    return InlineKeyboardMarkup(rows)


def back_home() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[_btn("🏠 Back to Menu", encode("home"), PRIMARY)]])




def giveaway_setup_mode_keyboard(session_key: str) -> InlineKeyboardMarkup:
    """Choose full details or a fast, manually-ended share-link giveaway."""
    return InlineKeyboardMarkup([
        [_btn("🧾 FULL SETUP", encode("gw_setup_mode", "full", session_key), SUCCESS)],
        [_btn("⚡ QUICK LINK · MANUAL END", encode("gw_setup_mode", "quick", session_key), PRIMARY)],
        [_btn("↩️ BACK TO CHANNELS", encode("gw_back", "setup_mode", session_key), PRIMARY)],
        [_btn("✖️ CANCEL SETUP", encode("gw_cancel", "setup_mode", session_key), DANGER)],
    ])


def giveaway_step_keyboard(step: str, session_key: str) -> InlineKeyboardMarkup:
    """Optional fields can be skipped; every step can go back or cancel.
    The session key makes buttons from an earlier wizard run harmless."""
    optional = {"description", "prize", "duration", "min_votes", "max_winners"}
    rows = []
    if step in optional:
        rows.append([_btn("⏭ SKIP THIS STEP", encode("gw_skip", step, session_key), SUCCESS)])
    rows.append([
        _btn("↩️ BACK", encode("gw_back", step, session_key), PRIMARY),
        _btn("✖️ CANCEL", encode("gw_cancel", step, session_key), DANGER),
    ])
    return InlineKeyboardMarkup(rows)


def multi_vote_mode_keyboard(session_key: str) -> InlineKeyboardMarkup:
    """Host chooses the voting rule for this giveaway, with a back path."""
    return InlineKeyboardMarkup([
        [_btn("🔁 MULTI VOTING · ON", encode("gw_multi", "on", session_key), SUCCESS)],
        [_btn("1️⃣ ONE VOTE TOTAL · OFF", encode("gw_multi", "off", session_key), PRIMARY)],
        [
            _btn("↩️ BACK", encode("gw_back", "voting", session_key), PRIMARY),
            _btn("✖️ CANCEL", encode("gw_cancel", "voting", session_key), DANGER),
        ],
    ])


def self_vote_mode_keyboard(session_key: str) -> InlineKeyboardMarkup:
    """Host explicitly chooses whether contestants may vote for themselves."""
    return InlineKeyboardMarkup([
        [_btn("✅ SELF VOTING · ON", encode("gw_self_vote", "on", session_key), SUCCESS)],
        [_btn("🚫 SELF VOTING · OFF", encode("gw_self_vote", "off", session_key), PRIMARY)],
        [
            _btn("↩️ BACK", encode("gw_back", "self_voting", session_key), PRIMARY),
            _btn("✖️ CANCEL", encode("gw_cancel", "self_voting", session_key), DANGER),
        ],
    ])


def vote_button(
    giveaway_id: str,
    participant_id: str,
    votes: int = 0,
    bot_username: str | None = None,
) -> InlineKeyboardMarkup:
    """Channel CTA opens the bot DM; it never casts a vote in the channel.

    The DM deep-link carries only the opaque participant record ID. The bot
    re-loads the participant and giveaway from storage before offering a
    confirmation button, then verifies membership before recording the vote.
    A callback fallback is retained only for isolated legacy/unit contexts
    that do not know the bot username.
    """
    label = f"{sc('VOTE')} · {votes}"
    if bot_username:
        username = bot_username.lstrip("@")
        url = f"https://t.me/{username}?start=vote_{participant_id}"
        try:
            btn = InlineKeyboardButton(label, url=url, style="success")
        except TypeError:
            btn = InlineKeyboardButton(label, url=url)
    else:
        data = encode("vote", giveaway_id, participant_id)
        try:
            btn = InlineKeyboardButton(label, callback_data=data, style="success")
        except TypeError:
            btn = InlineKeyboardButton(label, callback_data=data)
    return InlineKeyboardMarkup([[btn]])


def vote_membership_gate_keyboard(participant_id: str, targets: list[tuple[str, str | None]]) -> InlineKeyboardMarkup:
    """Join buttons plus a live re-check before the voter sees confirmation."""
    rows = [[_url_btn(f"📢 Join {label}", url, SUCCESS)] for label, url in targets if url]
    rows.append([_btn("✅ CHECK MEMBERSHIP", encode("vote_membership", participant_id), PRIMARY)])
    return InlineKeyboardMarkup(rows)


def vote_confirmation_keyboard(participant_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [_btn("✅ Confirm vote", encode("vote_confirm", participant_id), SUCCESS)],
        [_btn("Cancel", encode("home"), PRIMARY)],
    ])


def review_buttons(participant_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        _btn("✅ Approve", encode("review_ok", participant_id), SUCCESS),
        _btn("❌ Reject", encode("review_no", participant_id), DANGER),
    ]])


def photo_review_buttons(review_id: str) -> InlineKeyboardMarkup:
    """Photo decisions are separate from participant-name/entry decisions."""
    return InlineKeyboardMarkup([[
        _btn("✅ Approve photo", encode("photo_ok", review_id), SUCCESS),
        _btn("❌ Reject photo", encode("photo_no", review_id), DANGER),
    ]])


def payment_review_buttons(payment_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [_btn("✅ Approve", encode("pay_ok", payment_id), SUCCESS),
         _btn("❌ Reject", encode("pay_no", payment_id), DANGER)],
        [_btn("🔎 View Details", encode("pay_view", payment_id), PRIMARY)],
    ])


def host_dashboard(giveaway_id: str) -> InlineKeyboardMarkup:
    """Redesigned host dashboard: grouped by purpose — insight, votes,
    moderation, then the danger zone. Same callbacks as before."""
    rows = [
        [_btn("📈 Analytics", encode("h_analytics", giveaway_id), PRIMARY),
         _btn("🏆 Leaderboard", encode("h_leaderboard", giveaway_id), PRIMARY)],
        [_btn("👥 Participants", encode("h_participants", giveaway_id), PRIMARY),
         _btn("⚠️ Reviews", encode("h_reviews", giveaway_id), PRIMARY)],
        [_btn("➕ Add Votes", encode("pg_addv", giveaway_id), SUCCESS),
         _btn("➖ Remove Votes", encode("pg_remv", giveaway_id), DANGER)],
        [_btn("🚫 Disqualify", encode("h_disq", giveaway_id), DANGER),
         _btn("↩️ Undo Last", encode("h_undo", giveaway_id), DANGER)],
        [_btn("⏹ End Giveaway", encode("h_end", giveaway_id), DANGER)],
        [_btn("🏠 Back to Menu", encode("home"))],
    ]
    return InlineKeyboardMarkup(rows)


def disqualify_menu_keyboard(giveaway_id: str) -> InlineKeyboardMarkup:
    """Shown from the 🚫 Disqualify User dashboard button. Disqualifying
    and undisqualifying are both entered by typing the participant's
    Telegram user ID (spec: "it will ask for user id to do this"), so
    this menu just picks which direction and sets the awaiting-state."""
    rows = [
        [_btn("❌ Disqualify User", encode("h_disq_start", giveaway_id), DANGER)],
        [_btn("♻️ Undisqualify User", encode("h_undisq_start", giveaway_id), SUCCESS)],
        [_btn("‹ Dashboard", encode("pg_dash", giveaway_id), PRIMARY)],
    ]
    return InlineKeyboardMarkup(rows)


def disqualified_vote_button(giveaway_id: str, participant_id: str) -> InlineKeyboardMarkup:
    """Replaces a contestant's normal 🗳 Vote button in the channel once
    they've been disqualified — tapping it never registers a vote, it
    just tells the tapper the entry is disqualified (see host.py's
    h_disq_noop handler)."""
    return InlineKeyboardMarkup([[
        _btn("🚫 Disqualified — Voting Closed", encode("h_disq_noop", giveaway_id, participant_id), DANGER)
    ]])


def end_giveaway_confirm_keyboard(giveaway_id: str) -> InlineKeyboardMarkup:
    """Confirmation step shown BEFORE a giveaway is actually ended.
    Ending is irreversible (winners get selected and announced in the
    channel), so tapping ⏹ End must never end it immediately — this is
    the fix for that reported bug."""
    return InlineKeyboardMarkup([
        [_btn("⏹ Yes, End It", encode("h_endconfirm", giveaway_id), DANGER)],
        [_btn("✖️ Cancel", encode("h_endcancel", giveaway_id), PRIMARY)],
    ])


def user_voting_details_keyboard(user_id, page: int, total_pages: int) -> InlineKeyboardMarkup:
    """Keyboard for the owner-only /admin 'Search Voting Details by User
    ID' screen. Prev/Next edit the same message in place (same pattern
    as the other paged screens); 🔎 New Search re-arms the
    awaiting-input flow for another lookup without retyping a command."""
    rows = []
    nav = []
    if page > 1:
        nav.append(_btn("‹ Prev", encode("av_uvpage", str(user_id), str(page - 1)), PRIMARY))
    if page < total_pages:
        nav.append(_btn("Next ›", encode("av_uvpage", str(user_id), str(page + 1)), PRIMARY))
    if nav:
        rows.append(nav)
    rows.append([_btn("🔎 New Search", encode("av_uvsearch"), PRIMARY)])
    return InlineKeyboardMarkup(rows)


def user_lookup_start_keyboard() -> InlineKeyboardMarkup:
    """Shown while the owner is asked to type a Telegram User ID."""
    return InlineKeyboardMarkup([[_btn("🔎 Search Voting Details", encode("av_uvsearch"), PRIMARY)]])


def plan_list(plans) -> InlineKeyboardMarkup:
    rows = [
        [_btn(f"💎 {p.data['name']} — ₹{p.data['price_inr']}", encode("plan", p.id), SUCCESS)]
        for p in plans
    ]
    rows.append([_btn("🏠 Back to Menu", encode("home"), PRIMARY)])
    return InlineKeyboardMarkup(rows)


def tie_break_picker(giveaway_id: str, candidate_ids: list[str], names_by_id: dict, selected: set | None = None) -> InlineKeyboardMarkup:
    selected = selected or set()
    rows = []
    for pid in candidate_ids:
        check = "✅ " if pid in selected else "▫️ "
        style = SUCCESS if pid in selected else PRIMARY
        rows.append([_btn(f"{check}{names_by_id.get(pid, pid)}", encode("tiepick", giveaway_id, pid), style)])
    rows.append([_btn("🏁 Announce Winners", encode("tieconfirm", giveaway_id), SUCCESS)])
    return InlineKeyboardMarkup(rows)


def confirm_cancel(action: str, *args) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        _btn("💳 I've Paid", encode(f"{action}_done", *args), SUCCESS),
        _btn("✖️ Cancel", encode("home"), DANGER),
    ]])


def giveaway_picker(giveaways, action_prefix: str) -> InlineKeyboardMarkup:
    """Pick a running giveaway; short ID suffixes distinguish repeated titles."""
    rows = []
    for g in giveaways:
        title = str(g.data.get("title") or "Untitled").strip()
        short_id = str(g.id).rsplit("_", 1)[-1][-6:]
        label = f"🟢 {title[:34]} · #{short_id}"
        rows.append([_btn(label, encode(action_prefix, g.id), PRIMARY)])
    rows.append([_btn("🏠 Back to Menu", encode("home"))])
    return InlineKeyboardMarkup(rows)


def participant_picker(participants, giveaway_id: str, action_prefix: str) -> InlineKeyboardMarkup:
    """Pick a participant by tapping instead of typing/copy-pasting their ID."""
    rows = []
    for p in participants:
        label = f"{p.data.get('name')} — {p.data.get('votes', 0)} votes"
        rows.append([_btn(label, encode(action_prefix, giveaway_id, p.id), PRIMARY)])
    rows.append([_btn("🏠 Back to Menu", encode("home"))])
    return InlineKeyboardMarkup(rows)


def winner_count_picker(action_prefix: str) -> InlineKeyboardMarkup:
    rows = [[
        _btn(str(n), encode(action_prefix, str(n)), PRIMARY) for n in (1, 2, 3, 5, 10)
    ]]
    return InlineKeyboardMarkup(rows)


def min_votes_picker(action_prefix: str) -> InlineKeyboardMarkup:
    rows = [[
        _btn(str(n), encode(action_prefix, str(n)), PRIMARY) for n in (0, 1, 5, 10, 25)
    ]]
    return InlineKeyboardMarkup(rows)


def share_giveaway_keyboard(join_url: str) -> InlineKeyboardMarkup:
    """Shown to the host right after instant creation — the link itself is
    the only thing that needs to leave the bot; there is no separate
    channel announcement step to configure."""
    return InlineKeyboardMarkup([
        [_url_btn("📤 Share Link", f"https://t.me/share/url?url={join_url}", SUCCESS)],
        [_btn("🏠 Back to Menu", encode("home"))],
    ])


def channels_menu_keyboard(channels, active_id: str | None) -> InlineKeyboardMarkup:
    """My Channels screen. Each row's callback carries only the internal
    CHANNEL record id — never the raw Telegram chat_id — so the handler
    can (and must) re-verify ownership from the stored record itself."""
    rows = []
    for c in channels:
        marker = "🟢 " if c.id == active_id else "⚪️ "
        label = f"{marker}{c.data.get('title', 'Untitled')}"
        rows.append([
            _btn(label, encode("ch_select", c.id), PRIMARY),
            _btn("🗑", encode("ch_remove", c.id), DANGER),
        ])
    rows.append([_btn("➕ Connect Channel", encode("ch_add"), SUCCESS)])
    rows.append([_btn("🏠 Back to Menu", encode("home"))])
    return InlineKeyboardMarkup(rows)


def host_channel_picker_keyboard(channels, active_id: str | None, session_key: str) -> InlineKeyboardMarkup:
    """Legacy Premium channel picker; retained for the separate Force Join area."""
    rows = []
    for c in channels:
        marker = "🟢 " if c.id == active_id else "⚪️ "
        label = f"{marker}{c.data.get('title', 'Untitled')}"
        rows.append([_btn(label, encode("gw_host_pick", c.id, session_key), PRIMARY)])
    rows.append([_btn("➕ Connect Channel", encode("ch_add"), SUCCESS)])
    rows.append([_btn("🏠 Back to Menu", encode("home"))])
    return InlineKeyboardMarkup(rows)


def giveaway_host_channel_picker_keyboard(channels, session_key: str) -> InlineKeyboardMarkup:
    """Per-giveaway destination picker, backed by GIVEAWAY_HOST_CHANNEL records."""
    rows = []
    for channel in channels:
        label = f"📢 {channel.data.get('title', 'Untitled')}"
        rows.append([_btn(label, encode("gw_host_pick", channel.id, session_key), PRIMARY)])
    rows.append([_btn("➕ ADD A CHANNEL LINK", encode("gw_host_add", session_key), SUCCESS)])
    rows.append([_btn("✖️ CANCEL", encode("home"), DANGER)])
    return InlineKeyboardMarkup(rows)


def giveaway_host_channel_input_keyboard(session_key: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [_btn("↩️ BACK TO CHANNELS", encode("gw_host_add_cancel", session_key), PRIMARY)],
        [_btn("✖️ CANCEL", encode("home"), DANGER)],
    ])


def join_channel_picker_keyboard(other_channels, session_key: str) -> InlineKeyboardMarkup:
    """Choose Force Join independently from the hosting destination."""
    rows = [[_btn("✅ USE DEFAULT FORCE JOIN", encode("gw_join_default", session_key), SUCCESS)]]
    for c in other_channels:
        label = c.data.get("title", "Untitled")
        rows.append([_btn(f"🔒 {label}", encode("gw_join_pick", c.id, session_key), PRIMARY)])
    rows.append([_btn("↩️ BACK TO HOST CHANNEL", encode("gw_back_join", session_key), PRIMARY)])
    return InlineKeyboardMarkup(rows)


def remove_channel_confirm_keyboard(channel_record_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [_btn("🗑 Yes, remove it", encode("ch_remove_confirm", channel_record_id), DANGER),
         _btn("✖️ Cancel", encode("channels"), PRIMARY)],
    ])


def premium_required_keyboard() -> InlineKeyboardMarkup:
    """Shown wherever a Premium-only feature is gated (spec: '/premium
    will show a message that you don't have premium and below that a
    Premium and Home option')."""
    return InlineKeyboardMarkup([
        [_btn("💎 Go Premium", encode("premium"), SUCCESS),
         _btn("🏠 Back to Menu", encode("home"), PRIMARY)],
    ])


def add_channel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[_btn("✖️ Cancel", encode("channels"), DANGER)]])


def channel_error_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [_btn("🔁 Retry", encode("ch_add"), PRIMARY)],
        [_btn("🔗 Channels", encode("channels"))],
    ])


def channel_connected_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[_btn("🔗 Channels", encode("channels"), SUCCESS)]])


def access_denied_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[_btn("🏠 Back to Menu", encode("home"), PRIMARY)]])


def giveaway_membership_gate_keyboard(giveaway_id: str, targets: list[tuple[str, str | None]]) -> InlineKeyboardMarkup:
    """targets: (display_label, join_url_or_None) for each channel the
    user hasn't joined yet. A missing url (e.g. a private channel the bot
    couldn't build an invite link for) just skips that button — Check
    Membership still re-verifies everything live."""
    rows = [[_url_btn(f"📢 Join {label}", url, SUCCESS)] for label, url in targets if url]
    rows.append([_btn("✅ Check Membership", encode("check_giveaway_membership", giveaway_id), PRIMARY)])
    return InlineKeyboardMarkup(rows)


def resubmit_keyboard(giveaway_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[_btn("🔄 Resubmit Entry", encode("resubmit", giveaway_id), SUCCESS)]])

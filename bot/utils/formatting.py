"""
utils/formatting.py

Premium visual layer (spec section 13). Telegram genuinely does not allow
a bot to change the client's native font or a button's background color —
that's a real platform limitation, not something this file works around
by lying about it. What it DOES do for a premium look, all fully
supported everywhere:

  - Headings and all visible text use the shared ZEVIX signature typeface
    (utils.small_caps.sc), preserving HTML tags, URLs, handles and code.
  - Consistent premium badges, dividers, and iconography.
  - Clean, consistent spacing and section structure on every screen.

If you paste any of these strings outside Telegram (e.g. into a plain
text file) the bold glyphs still show correctly — they're real characters,
not a rendering trick tied to Telegram's HTML parser.
"""
from __future__ import annotations
import html
from datetime import datetime, timezone
from utils.premium_style import premium_mono, badge, DIVIDER, DIVIDER_DOTTED
from utils.premium_emoji import tg_emoji
from utils.small_caps import sc, display

CROWN = "👑"
DIAMOND = "💎"
TROPHY = "🏆"
FIRE = "🔥"
SPARKLE = "✨"
MEDALS = ["🥇", "🥈", "🥉"]


def esc(text) -> str:
    """Escape untrusted free text (participant names, giveaway titles/
    descriptions/prizes, payment references, plan names, etc.) before it's
    interpolated into a parse_mode='HTML' message. Without this, a user
    could put '<a href=...>' or '<b>' in something as simple as their
    display name and have it render as a spoofed link or broken markup
    in messages shown to other users — including public channel posts
    (winner announcements, giveaway listings) that anyone can trigger
    just by registering or creating a giveaway."""
    if text is None:
        return ""
    return html.escape(str(text))


def fmt_time(ts: float | None) -> str:
    if not ts:
        return "—"
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%d %b %Y, %H:%M UTC")


def _display_tz():
    """Resolves CONFIG.display_timezone to a tzinfo, falling back to UTC if
    the name is unknown or the tz database isn't present on this host.
    Imported lazily so utils/formatting.py stays importable in tests that
    never load config."""
    try:
        from zoneinfo import ZoneInfo
        from config import CONFIG
        name = getattr(CONFIG, "display_timezone", "UTC") or "UTC"
        if name.upper() == "UTC":
            return timezone.utc
        return ZoneInfo(name)
    except Exception:
        return timezone.utc


def fmt_time_exact(ts: float | None) -> str:
    """Exact timestamp DOWN TO THE SECOND — used by the Premium
    'Check Voting Details' screen, where the host needs to see precisely
    when each vote landed (fmt_time() above rounds to the minute, which
    is useless for spotting vote bursts / bot-like voting patterns).

    Records store created_at as a UTC epoch float, so the second is always
    exact; only the rendering timezone comes from DISPLAY_TIMEZONE."""
    if not ts:
        return "—"
    tz = _display_tz()
    label = "UTC" if tz is timezone.utc else datetime.fromtimestamp(ts, tz=tz).strftime("%Z")
    return datetime.fromtimestamp(ts, tz=tz).strftime(f"%d %b %Y, %H:%M:%S {label}")


def fmt_time_exact_short(ts: float | None) -> str:
    """Same exact-to-the-second stamp, compact form for list rows."""
    if not ts:
        return "—"
    return datetime.fromtimestamp(ts, tz=_display_tz()).strftime("%d %b, %H:%M:%S")


def voting_details_text(
    giveaway_title: str, rows: list[dict], page: int = 1, total_pages: int = 1,
) -> str:
    """Render the host-only, per-giveaway voting audit page.

    Caller must enforce host ownership and Premium access before displaying
    this information. Old vote records may not contain voter names, so show
    their numeric Telegram ID and explicitly label the missing name.
    """
    page_size = 8
    page = max(1, int(page or 1))
    total_pages = max(1, int(total_pages or 1))
    start = (page - 1) * page_size
    page_rows = rows[start:start + page_size]

    out = [heading("🗳", "Voting Details", esc(giveaway_title)), ""]
    if not rows:
        out.extend([f"ℹ️ {sc('No voting activity has been recorded yet')}.", "", DIVIDER])
        return "\n".join(out)

    for index, row in enumerate(page_rows, start=start + 1):
        voter_id = row.get("voter_id") or "—"
        voter_name = (row.get("voter_name") or "").strip()
        voter_display = esc(voter_name) if voter_name else f"<i>{sc('name not recorded')}</i>"
        target = esc(row.get("voted_for") or "Unknown participant")
        kind = esc(row.get("kind") or "VOTE")
        amount = int(row.get("amount") or 0)
        status = esc(row.get("status") or "valid")
        out.append(
            f"<b>{index}.</b> {kind} · {amount:+d}\n"
            f"👤 {voter_display} · <code>{esc(voter_id)}</code>\n"
            f"🏆 {target}\n"
            f"🕒 <code>{esc(fmt_time_exact(row.get('at')))}</code> · {status}"
        )
        if row.get("deduction_reason"):
            out.append(f"   <i>{sc('Reason')}: {esc(row['deduction_reason'])}</i>")
        out.append("")

    out.extend([DIVIDER, f"{sc('Page')} <b>{page}</b>/{total_pages}"] )
    return "\n".join(out)


def heading(icon: str, text: str, sub: str | None = None) -> str:
    """Standard section heading at the top of every screen (redesign:
    plain bold title, italic subtitle, progress-bar style divider).
    esc() is applied to untrusted text, then display() styles the heading."""
    lines = [f"{tg_emoji(icon)}  <b>{esc(display(text.title()))}</b>"]
    if sub:
        lines.append(f"<i>{esc(sub)}</i>")
    lines.append(DIVIDER)
    return "\n".join(lines)


def home_menu_text(username: str) -> str:
    """Original ZEVIX welcome copy; shared typography and mapped emoji apply globally."""
    name = esc(username) if username else "there"
    return (
        f"✨ <b>{sc('ZEVIX VOTING')}</b> ✨\n\n"
        f"╭─── 🗳 <b>{sc('YOUR GIVEAWAY SPACE')}</b> ───╮\n"
        f"🎁 {sc('Create and manage giveaways')}\n"
        f"🔗 {sc('Bring your channels together')}\n"
        f"📊 {sc('Review entries and follow live votes')}\n"
        f"⚙️ {sc('Keep every tool within reach')}\n"
        f"╰────────────────────────────╯\n\n"
        f"👋 {sc('Welcome')}, <b>{name}</b>.\n"
        f"👇 {sc('Choose a section below and make your next move.')}\n\n"
        f"⏤͟͞{sc('Developed by')} "
        '<a href="https://t.me/ur_GOJodaddy">− 𝐀𝐑𝐓𝐇𝐔𝐑 ♛</a>'
    )

# Set once at startup (main.post_init) so the card header can link to the bot.
_BOT_USERNAME: str = ""


def set_bot_username(username: str | None) -> None:
    global _BOT_USERNAME
    _BOT_USERNAME = (username or "").lstrip("@")


def _card_header() -> str:
    """"Z Ξ V I X Network" title line. Bold, and a link to the bot when its
    username is known — that is what gives it the coloured look in the
    channel. Falls back to plain bold if the username isn't available."""
    if _BOT_USERNAME:
        return f'<a href="https://t.me/{_BOT_USERNAME}"><b>Z Ξ V I X Network</b></a>'
    return "<b>Z Ξ V I X Network</b>"


def participant_card(
    name: str,
    telegram_id: int,
    votes: int,
    disqualified: bool = False,
    channel_url: str | None = None,
    channel_title: str | None = None,
) -> str:
    """Participant card with a source-channel link when Telegram exposes one.

    The inline Vote button next to this card opens the participant's voting
    deep-link. Private channel links are only shown when an existing usable
    invite URL is exposed; no invite links are created or rotated here.
    """
    channel_label = esc(channel_title or "Open channel")
    if channel_url and str(channel_url).startswith("https://t.me/"):
        channel_line = f'🔗 <b>Channel:</b> <a href="{esc(channel_url)}">{channel_label}</a>\n'
    elif channel_title:
        channel_line = f"🔗 <b>Channel:</b> {channel_label}\n"
    else:
        channel_line = ""

    if disqualified:
        return (
            f"🚫 <b>DISQUALIFIED</b>\n"
            f"{channel_line}"
            f"😎 <b>Name:</b> <s>{esc(name)}</s>\n"
            f"💌 <b>ID:</b> <code>{telegram_id}</code>"
        )
    return (
        f"{channel_line}"
        f"😎 <b>Nᴀᴍᴇ: {esc(name)}</b>\n"
        f"❤️ <b>ID:</b> <code>{telegram_id}</code>"
    )

def giveaway_announcement(title: str, description: str, prize: str, min_votes: int,
                           max_winners: int, giveaway_id: str) -> str:
    """The card posted INTO the channel when a giveaway is created —
    what participants see and tap to join. Redesign: title banner, a
    quote-block of key facts, and a clear call to action."""
    lines = [heading(SPARKLE, "Giveaway Live", title), ""]
    if description:
        lines.append(esc(description))
        lines.append("")
    lines.append(
        f"<blockquote>🎁 Prize · <b>{esc(prize) or '—'}</b>\n"
        f"🗳 Min. votes · <b>{min_votes}</b>\n"
        f"🏆 Winners · <b>{max_winners}</b></blockquote>"
    )
    lines.append("")
    lines.append("👇 <b>Tap below to join &amp; start voting</b>")
    return "\n".join(lines)


def dashboard_text(title: str, stats: dict) -> str:
    return (
        f"{heading('🎁', 'Giveaway Dashboard', title)}\n\n"
        f"<blockquote>"
        f"📊 Participants  <b>{stats.get('participants', 0)}</b>\n"
        f"🗳 Valid votes  <b>{stats.get('valid_votes', 0)}</b>\n"
        f"⚠️ Pending reviews  <b>{stats.get('pending_review', 0)}</b>"
        f"</blockquote>\n"
        f"✅ Approved <b>{stats.get('approved', 0)}</b>  ·  ❌ Rejected <b>{stats.get('rejected', 0)}</b>\n"
        f"➕ Manual <b>{stats.get('manual_votes', 0)}</b>  ·  ➖ Deducted <b>{stats.get('deducted_votes', 0)}</b>"
    )


def premium_plan_card(name: str, price_inr: int, duration_days: int) -> str:
    # sc() runs before esc(), never after — see heading()'s docstring for why.
    return f"{DIAMOND} <b>{esc(sc(name))}</b> — ₹{price_inr}\n📅 {duration_days} {sc('days')}"


def premium_status_text(active: bool, plan_id: str | None, started_at: float | None,
                         expires_at: float | None) -> str:
    status_badge = badge(f"🟢 {sc('Active')}") if active else badge(f"🔴 {sc('Not Active')}")
    return (
        f"{heading(DIAMOND, 'My Premium')}\n\n"
        f"{sc('Status')}: {status_badge}\n"
        f"{sc('Plan')}: {premium_mono(esc(plan_id)) if plan_id else '—'}\n"
        f"{sc('Started')}: {fmt_time(started_at)}\n"
        f"{sc('Expires')}: {fmt_time(expires_at)}\n"
    )


def premium_checkout_text(plan_name: str, price_inr: int, duration_days: int,
                           payment_provider: str, instructions: str) -> str:
    """The Premium checkout/confirm screen — redesigned as a clean,
    divider-boxed card instead of a plain wall of text."""
    return (
        f"{heading(DIAMOND, 'Confirm Premium')}\n\n"
        f"🏷 {sc('Plan')}: <b>{esc(sc(plan_name))}</b>\n"
        f"💰 {sc('Price')}: <b>₹{price_inr}</b>\n"
        f"📅 {sc('Duration')}: <b>{duration_days} {sc('days')}</b>\n"
        f"{DIVIDER_DOTTED}\n"
        f"💳 {sc('Payment method')}: <b>{esc(sc(payment_provider))}</b>\n\n"
        f"{esc(instructions)}\n\n"
        f"👉 {sc('After paying, tap Payment Done below and send your transaction ID')}."
    )


def premium_payment_done_prompt() -> str:
    return (
        f"{heading('📸', 'Payment Screenshot')}\n\n"
        f"{sc('Please send a screenshot of your payment as a photo now')}.\n\n"
        f"{sc('You can add the transaction ID / UTR as the photo caption (optional)')}.\n\n"
        f"{sc('Your Premium will activate once an admin manually verifies the payment')}."
    )


def premium_plans_header() -> str:
    return heading("📦", "Premium Plans")


PREMIUM_FEATURES = [
    ("🔗", "Custom channels", "/channels", "Remove the default channel and connect your own — add multiple channels for hosting and for the join gate."),
    ("🖼", "Channel photo monitoring", "(automatic)", "Every photo posted in your connected channel(s) is scanned; if something looks like a Telegram ToS violation you're DMed privately — nothing is ever posted about it in the channel."),
    ("🏆", "Premium leaderboard", "/leaderboard <id>", "Richer stats — first/last vote timestamps for every contestant, not just the free top-10 list."),
    ("📸", "Photo-verified entries", "/submitphoto <id>", "Require participants to submit a photo with their entry, AI-checked before it's accepted."),
]


def premium_command_list_text(active: bool) -> str:
    """/premium — spec: show ALL premium commands/features. Usable
    (described as available) when active; when not, the caller instead
    shows premium_required_text() with the Premium/Home buttons, so this
    text is only ever rendered for an active Premium account."""
    lines = [heading(DIAMOND, "Premium Features"), ""]
    for icon, name, cmd, desc in PREMIUM_FEATURES:
        lines.append(f"{icon} <b>{esc(sc(name))}</b> — <code>{esc(cmd)}</code>\n    {esc(desc)}")
        lines.append("")
    lines.append(sc("Note: AI name-verification for entering a giveaway is free for everyone — it never requires Premium."))
    return "\n".join(lines).rstrip()


def owner_overview_text(stats: dict) -> str:
    return (
        f"{heading(CROWN, 'Dashboard')}\n\n"
        f"🎁 {sc('Giveaways')}: <b>{stats['total_giveaways']}</b> ({stats['active_giveaways']} {sc('active')})\n"
        f"💰 {sc('Pending payments')}: <b>{stats['pending_payments']}</b>\n"
        f"✅ {sc('Approved payments')}: <b>{stats['approved_payments']}</b>\n"
        f"{DIAMOND} {sc('Premium accounts')}: <b>{stats['premium_accounts']}</b>\n"
    )


def payment_verification_card_text(user_id: int, plan_name: str, amount_inr: int,
                                    reference: str, submitted_at: float) -> str:
    """Shared by handlers/payment.py and handlers/admin.py — one card
    format instead of two near-duplicate f-strings (consolidated)."""
    return (
        f"{heading('💰', 'Payment Verification')}\n\n"
        f"👤 {sc('User')}: <code>{user_id}</code>\n"
        f"🏷 {sc('Plan')}: {esc(sc(plan_name or '—'))}\n"
        f"💵 {sc('Amount')}: ₹{amount_inr}\n"
        f"🧾 {sc('Reference')}: <code>{esc(reference)}</code>\n"
        f"🕒 {sc('Submitted')}: {fmt_time(submitted_at)}"
    )


CHANNEL_ERROR_MESSAGES = {
    "invalid_input": "Please send a valid channel username (e.g. <code>@mychannel</code>) or its numeric ID.",
    "not_found": "That channel couldn't be found. Make sure the username/ID is correct.",
    "not_a_channel": "That's not a Telegram channel — this only works with channels, not groups or users.",
    "requester_not_admin": "You must be an admin of that channel yourself to connect it here.",
    "bot_absent": "The bot isn't in that channel yet. Add it as a member first, then try again.",
    "bot_not_admin": "The bot is in the channel but isn't an admin. Promote it to admin, then try again.",
    "missing_permissions": "The bot is admin but is missing required permissions. Giveaway hosting requires Post, Edit and Delete Messages; Force Join only requires its own channel permissions. Grant the missing right(s), then try again.",
    "already_connected_self": "That channel is already connected to your account.",
    "already_connected_other": "That channel is already connected to a different account.",
}


def channels_menu_text(channels: list, active_id: str | None) -> str:
    lines = [heading("🔗", "My Channels"), ""]
    if not channels:
        lines.append(sc("You haven't connected any channels yet."))
        lines.append("")
        lines.append(f"👇 {sc('Tap')} <b>{sc('Add Channel')}</b> {sc('to connect one')}.")
        return "\n".join(lines)
    for c in channels:
        is_active = c.id == active_id
        marker = f"🟢 <b>{sc('Active')}</b>" if is_active else "⚪️"
        verified = f"✅ {sc('Verified')}" if c.data.get("verified") else f"⚠️ {sc('Needs re-verification')}"
        title = esc(c.data.get("title", "Untitled"))
        lines.append(f"{marker} {title}\n    {verified}")
        lines.append("")
    return "\n".join(lines).rstrip()


def add_channel_prompt_text() -> str:
    return (
        f"{heading('➕', 'ADD CHANNEL')}\n\n"
        f"Send the channel's <b>username</b> (e.g. <code>@mychannel</code>) or its numeric <b>ID</b>.\n\n"
        f"Before you send it, make sure:\n"
        f"1️⃣ The bot has been added to the channel\n"
        f"2️⃣ The bot has been made an <b>admin</b>\n"
        f"3️⃣ The bot's admin rights include <b>Post Messages</b> and <b>Edit Messages</b>\n\n"
        f"You must also be an admin of that channel yourself."
    )


def host_requires_channel_text() -> str:
    """Shown when a host tries to create a giveaway but hasn't connected
    any channel yet (multi-channel CONNECT system): only the person who
    added the bot to a channel, and who is themselves an admin of it, can
    host a giveaway there — so hosting always starts from Add Channel."""
    return (
        f"{heading('🔗', 'CONNECT A CHANNEL TO HOST')}\n\n"
        f"Only someone who has added this bot to a channel — and is "
        f"themselves an admin of it — can host a giveaway there.\n\n"
        f"{add_channel_prompt_text().split(chr(10) + chr(10), 1)[1]}"
    )


def host_pick_channel_text() -> str:
    """Explain that the selected destination is distinct from Force Join."""
    return (
        f"{heading('🔗', 'CHOOSE GIVEAWAY CHANNEL')}\n\n"
        "Choose the channel where this giveaway will be published. "
        "You and the bot must both be channel administrators.\n\n"
        "<b>This is separate from Force Join.</b> Selecting this channel "
        "will not change the channel participants must join."
    )


def giveaway_host_channel_empty_text() -> str:
    return (
        f"{heading('📢', 'CONNECT A GIVEAWAY CHANNEL')}\n\n"
        "Connect the channel where you want to publish this giveaway. "
        "The bot and your Telegram account must both be administrators there. "
        "The bot needs Post, Edit and Delete Messages rights so the live leaderboard can stay at the bottom.\n\n"
        "<b>Force Join settings will remain separate and unchanged.</b>"
    )


def giveaway_host_channel_input_text() -> str:
    return (
        f"{heading('🔗', 'ADD HOSTING CHANNEL')}\n\n"
        "Send the channel's @username or public t.me link.\n\n"
        "First add the bot to that channel as an administrator with Post, Edit and Delete Messages permissions. "
        "Your Telegram account must also be an administrator."
    )


def host_pick_join_channel_text(host_channel_title: str) -> str:
    """Optional Premium Force Join selection, kept independent of hosting."""
    return (
        f"{heading('🔒', 'FORCE JOIN CHANNEL')}\n\n"
        f"Giveaway hosting channel: <b>{esc(host_channel_title)}</b>.\n\n"
        "Now choose a separate Force Join requirement. This does not change "
        "where the giveaway is published. You can use the bot's default "
        "Force Join channel or one of your separately connected Force Join channels."
    )


def channel_error_text(code: str, detail: str = "") -> str:
    body = CHANNEL_ERROR_MESSAGES.get(code, "Something went wrong verifying that channel.")
    return f"{heading('❌', 'CHANNEL NOT CONNECTED')}\n\n{body}"


def channel_connected_text(title: str) -> str:
    return (
        f"{heading('✅', 'CHANNEL CONNECTED')}\n\n"
        f"<b>{esc(title)}</b> is now connected and verified.\n\n"
        f"Select it from My Channels to make it your active channel."
    )


def remove_channel_confirm_text(title: str) -> str:
    return (
        f"{heading('🗑', 'REMOVE CHANNEL')}\n\n"
        f"Disconnect <b>{esc(title)}</b>?\n\n"
        f"Giveaways already running there keep working, but new giveaways "
        f"won't be able to use it until you reconnect it."
    )


def channel_removed_text(title: str) -> str:
    return f"{heading('✅', 'CHANNEL REMOVED')}\n\n<b>{esc(title)}</b> has been disconnected."


def premium_required_text(feature: str) -> str:
    """Spec: non-Premium users see 'you don't have premium' plus a way to
    open 💎 Premium or go 🏠 Home — used for every Premium-gated action."""
    return (
        f"{heading('🔒', 'Premium Required')}\n\n"
        f"❌ {sc('You don')}'t have Premium.\n\n"
        f"<b>{esc(feature)}</b> {sc('is a Premium feature')}.\n\n"
        f"{sc('Upgrade to unlock it')}."
    )


def giveaway_membership_gate_text() -> str:
    """Per-giveaway join gate (spec: required_channels) — distinct from
    the bot-wide /start gate, since a Premium host's giveaway can require
    joining their OWN channel(s) instead of (or in addition to) the
    bot's default one."""
    return (
        f"{heading('🔒', 'JOIN REQUIRED')}\n\n"
        f"You need to join the channel(s) below before entering this giveaway.\n\n"
        f"These are membership requirements only. Your entry, contestant card and leaderboard "
        f"stay in the giveaway's selected hosting channel.\n\n"
        f"Once you've joined all required channels, tap ✅ Check Membership again."
    )


def access_denied_text() -> str:
    """Spec §8. Deliberately generic — never confirms or denies whether
    the resource the user tried to reach even exists, so a manipulated
    callback can't be used to enumerate other users' channel/giveaway ids."""
    return (
        f"{heading('🚫', 'ACCESS DENIED')}\n\n"
        f"You don't have permission to do that.\n\n"
        f"If you think this is a mistake, make sure you're using your own "
        f"account and that the item you're trying to reach still exists."
    )


def leaderboard_header(premium: bool = False) -> str:
    label = "Premium Leaderboard" if premium else "Leaderboard"
    icon = FIRE if premium else TROPHY
    return heading(icon, label)


def section_divider() -> str:
    return DIVIDER


def _mask_word(word: str) -> str:
    if not word:
        return word
    if len(word) <= 2:
        return word[0] + "*" * (len(word) - 1)
    return word[0] + "*" * (len(word) - 2) + word[-1]


def spoiler_mask(text: str) -> str:
    """The bot must never plainly state, quote, or repost content that
    violates Telegram's rules — not even while explaining WHY something
    was flagged as a violation. Whenever it needs to reference such
    content, this partially masks every word (first/last letter only,
    the rest replaced by '***'-style asterisks — enough to stay
    understandable) and wraps the whole thing in a real Telegram spoiler
    (<tg-spoiler>), so it's hidden behind a tap-to-reveal blur rather than
    sitting in plain, publicly-screenshottable text. Used for every
    moderation 'reason' shown to a human anywhere in the bot."""
    if not text or not text.strip():
        return ""
    masked = " ".join(_mask_word(w) for w in text.split(" "))
    return f"<tg-spoiler>{esc(masked)}</tg-spoiler>"


# ----------------------------------------------------------------------
# OWNER-ONLY: 🔎 Search Voting Details by User ID (/admin panel)
# ----------------------------------------------------------------------
USER_LOOKUP_PAGE_SIZE = 10


def invalid_user_id_text() -> str:
    return (
        f"⚠️ {sc('Invalid User Id')}\n\n"
        f"{sc('Please enter a valid numeric Telegram User ID')}."
    )


def user_not_found_text(user_id) -> str:
    out = [heading("🔎", "User Not Found"), ""]
    out.append(f"❌ {sc('No voting records were found')}.")
    out.append("")
    out.append(f"🆔 {sc('Searched Id')} : <code>{esc(user_id)}</code>")
    out.append("")
    out.append(f"{sc('Please check the User ID and try again')}.")
    return "\n".join(out)


def user_voting_details_text(profile: dict, page: int, total_pages: int) -> str:
    """Renders the user-centric lookup screen: profile once at the top,
    a compact summary, then that user's voting history — newest first,
    paginated (never the whole history in one message).
    """
    user_id = profile["user_id"]
    name = esc(profile.get("display_name")) or f"<i>{sc('Not Available')}</i>"
    username = profile.get("username")
    username_line = f"@{esc(username)}" if username else f"<i>{sc('Not Set')}</i>"

    out = [heading("🔎", "User Voting Details"), ""]
    out.append(f"👤 {sc('User')}")
    out.append(f"{sc('Name')} : {name}")
    out.append(f"{sc('Username')} : {username_line}")
    out.append(f"{sc('User Id')} : <code>{esc(user_id)}</code>")
    out.append("")
    out.append(f"🔗 {sc('Telegram')}")
    out.append(f"<code>tg://user?id={esc(user_id)}</code>")
    out.append("")
    out.append(DIVIDER)
    out.append("")
    out.append(f"📊 {sc('Voting Summary')}")
    out.append("")
    out.append(f"• {sc('Total Votes')} : <b>{profile['total_votes']}</b>")
    out.append(f"• {sc('Giveaways')} : <b>{profile['unique_giveaways']}</b>")
    out.append(f"• {sc('First Vote')} : {fmt_time_exact(profile.get('first_vote_at'))}")
    out.append(f"• {sc('Last Vote')} : {fmt_time_exact(profile.get('last_vote_at'))}")
    out.append("")
    out.append(DIVIDER)
    out.append("")
    out.append(f"🗳 {sc('Voting History')}")
    out.append("")

    history = profile["history"]
    start = (page - 1) * USER_LOOKUP_PAGE_SIZE
    page_rows = history[start:start + USER_LOOKUP_PAGE_SIZE]
    for offset, r in enumerate(page_rows, start=start + 1):
        line = f"<b>{offset}.</b> {sc('Voted For')} : <b>{esc(r['candidate_name'])}</b>"
        status_note = {
            "deducted": " • ⚠️ <i>deducted</i>",
            "undone": " • ↩️ <i>undone</i>",
        }.get(r.get("status"), "")
        line += status_note
        line += f"\n   🕒 <code>{esc(fmt_time_exact(r['at']))}</code>"
        out.append(line)
        out.append("")

    out.append(DIVIDER)
    out.append(f"{sc('Page')} <b>{page}</b>/{total_pages}")
    return "\n".join(out)

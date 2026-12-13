"""
handlers/owner.py
/admin — owner-only global control panel.
Verified against numeric Telegram Owner/Admin IDs, never usernames.
"""
from __future__ import annotations
import asyncio
from telegram import Update, InlineKeyboardMarkup, InlineKeyboardButton
from telegram.ext import ContextTypes
from telegram.error import Forbidden, BadRequest, RetryAfter, TelegramError
from config import CONFIG
from services.premium_service import PremiumService
from services.analytics import AnalyticsService
from services.audit_service import AuditService
from services.voter_lookup_service import VoterLookupService
from security.permissions import Permissions
from security.validation import validate_telegram_id
from security.callbacks import decode
from utils.telegram_helpers import safe_edit
from utils.formatting import (
    fmt_time, esc, user_voting_details_text, user_not_found_text,
    invalid_user_id_text, USER_LOOKUP_PAGE_SIZE,
)
from utils.keyboards import user_voting_details_keyboard, user_lookup_start_keyboard, review_buttons
from utils.helpers import clear_awaiting_states
from utils import premium_emoji

HELP = (
    "👑 <b>ADMIN</b>\n\n"
    "<code>/admin overview</code>\n"
    "<code>/admin storage</code>\n"
    "<code>/admin ai</code>\n"
    "<code>/admin filter view|add &lt;term&gt;|remove &lt;term&gt;</code>\n"
    "<code>/admin moderation</code> — list channel post-scanning status\n"
    "<code>/admin moderation &lt;bootstrap|chat_id|@handle&gt; on|off</code>\n"
    "<code>/admin premiumemoji</code> — turn premium custom emoji on/off\n"
    "<code>/admin plan create &lt;plan_id&gt; | &lt;name&gt; | &lt;days&gt; | &lt;price_inr&gt;</code>\n"
    "<code>/admin plan list</code>\n"
    "<code>/admin plan remove &lt;plan_id&gt;</code>\n"
    "<code>/admin premium grant &lt;user_id&gt; &lt;days&gt;</code>\n"
    "<code>/admin premium revoke &lt;user_id&gt;</code>\n"
    "<code>/admin payadmin add|remove &lt;user_id&gt;</code>\n"
    "<code>/admin admins add|remove &lt;user_id&gt;</code>\n"
    "<code>/admin admins list</code>\n"
    "<code>/admin transactions [user &lt;id&gt;|ref &lt;reference&gt;]</code>\n"
    "<code>/admin voters &lt;user_id&gt;</code>\n"
    "<code>/admin banner</code>\n"
    "<code>/admin paymentqr</code>\n"
    "<code>/admin audit</code>\n"
    "<code>/admin security</code>\n"
    "<code>/admin review</code>\n"
    "<code>/admin analytics [days]</code>\n"
    "<code>/admin health</code>\n"
    "<code>/admin backup [now]</code>\n"
    "<code>/admin maintenance on|off</code>\n"
    "<code>/broadcast</code>\n"
)


async def admin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    permissions: Permissions = context.bot_data["permissions"]
    if not permissions.is_bot_admin(update.effective_user.id):
        await update.message.reply_text("❌ Unknown command.")
        return
    args = context.args
    if not args:
        await update.message.reply_text(HELP, parse_mode="HTML")
        return
    sub, rest = args[0].lower(), args[1:]
    dispatch = {
        "overview": lambda: _overview(update, context),
        "storage": lambda: _storage(update, context),
        "ai": lambda: _ai(update, context),
        "filter": lambda: _filter(update, context, rest),
        "moderation": lambda: _moderation(update, context, rest),
        "premiumemoji": lambda: _premiumemoji(update, context, rest),
        "plan": lambda: _plan(update, context, rest),
        "premium": lambda: _premium(update, context, rest),
        "payadmin": lambda: _payadmin(update, context, rest),
        "admins": lambda: _admins(update, context, rest),
        "audit": lambda: _audit(update, context),
        "security": lambda: _security_audit(update, context),
        "review": lambda: _moderation_review_dashboard(update, context),
        "analytics": lambda: _analytics_dashboard(update, context, rest),
        "health": lambda: _health_dashboard(update, context),
        "backup": lambda: _backup_dashboard(update, context, rest),
        "maintenance": lambda: _maintenance_toggle(update, context, rest),
        "transactions": lambda: _transactions(update, context, rest),
        "voters": lambda: _voters(update, context, rest),
        "banner": lambda: _banner_start(update, context),
        "paymentqr": lambda: _paymentqr_start(update, context),
    }
    action = dispatch.get(sub)
    if action is None:
        await update.message.reply_text(HELP, parse_mode="HTML")
    else:
        await action()


async def _premiumemoji(update, context, rest):
    settings = context.bot_data.get("bot_settings")
    if settings is None:
        await update.message.reply_text("❌ Bot settings are not ready yet.")
        return
    if rest:
        choice = rest[0].lower()
        if choice not in {"on", "off"}:
            await update.message.reply_text("Usage: /admin premiumemoji [on|off]")
            return
        enabled = choice == "on"
        await settings.set_premium_emoji_enabled(enabled)
        audit = context.bot_data.get("audit_service")
        if audit:
            await audit.log("premium_emoji_enabled" if enabled else "premium_emoji_disabled", update.effective_user.id)
    await update.message.reply_text(
        _premiumemoji_panel_text(settings.premium_emoji_enabled),
        parse_mode="HTML",
        reply_markup=_premiumemoji_panel_keyboard(settings.premium_emoji_enabled),
    )


def _premiumemoji_panel_text(enabled: bool) -> str:
    state = "✅ ON" if enabled else "🚫 OFF"
    return (
        "🌟 <b>PREMIUM EMOJI SETTINGS</b>\n\n"
        f"Status: <b>{state}</b>\n"
        "When ON, configured Telegram custom emojis are used in supported messages and buttons.\n"
        "When OFF, the bot keeps normal Unicode emojis.\n\n"
        "This setting is saved and survives bot restarts."
    )


def _premiumemoji_panel_keyboard(enabled: bool) -> InlineKeyboardMarkup:
    action = "off" if enabled else "on"
    label = "🚫 Turn OFF" if enabled else "✅ Turn ON"
    return InlineKeyboardMarkup([[InlineKeyboardButton(label, callback_data=f"admin_pemoji:{action}")]])


async def premium_emoji_toggle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    permissions: Permissions = context.bot_data["permissions"]
    if not permissions.is_bot_admin(update.effective_user.id):
        await query.answer("❌ Only bot administrators can change this setting.", show_alert=True)
        return
    _, _, choice = (query.data or "").partition(":")
    if choice not in {"on", "off"}:
        await query.answer("Invalid setting action.", show_alert=True)
        return
    settings = context.bot_data.get("bot_settings")
    if settings is None:
        await query.answer("Settings are not ready yet.", show_alert=True)
        return
    enabled = choice == "on"
    await settings.set_premium_emoji_enabled(enabled)
    audit = context.bot_data.get("audit_service")
    if audit:
        await audit.log("premium_emoji_enabled" if enabled else "premium_emoji_disabled", update.effective_user.id)
    await query.edit_message_text(
        _premiumemoji_panel_text(enabled), parse_mode="HTML",
        reply_markup=_premiumemoji_panel_keyboard(enabled),
    )
    await query.answer("Premium emoji enabled." if enabled else "Premium emoji disabled.")


async def _overview(update, context):
    analytics: AnalyticsService = context.bot_data["analytics"]
    stats = await analytics.owner_overview()
    from utils.formatting import owner_overview_text
    await update.message.reply_text(owner_overview_text(stats), parse_mode="HTML")


async def _storage(update, context):
    storage = context.bot_data["storage"]
    h = storage.health()
    await update.message.reply_text(
        "🗄 <b>STORAGE</b>\n\n"
        f"Status: {h['status']}\nRecords: {h['records']}\n"
        f"Last successful write: {fmt_time(h['last_write_ok'])}\n"
        f"Consecutive failures: {h['consecutive_failures']}\n"
        f"Last error: {h['last_write_error'] or '—'}\n\n"
        "<i>Telegram message history cannot be auto-replayed by a bot. "
        "Recovery uses a local snapshot file — see storage/telegram_storage.py.</i>",
        parse_mode="HTML",
    )


async def _ai(update, context):
    pool = context.bot_data["api_pool"]
    h = pool.health_report()
    lines = [
        "🤖 <b>AI SYSTEM</b>\n",
        f"Configured Keys: {h['configured_keys']}",
        f"Healthy: {h['healthy']}",
        f"Cooldown: {h['cooldown']}",
        f"Unhealthy: {h['unhealthy']}",
    ]
    if h["wrong_format"]:
        lines.append(
            f"\n⚠️ <b>{h['wrong_format']}/{h['configured_keys']} key(s) have the wrong format</b> "
            "(expected Groq API keys starting with gsk_). Replace invalid keys in Railway Variables."
        )
    failing = [k for k in h["keys"] if k["last_error"]]
    if failing:
        lines.append("\n<b>Recent errors:</b>")
        for k in failing[:10]:
            lines.append(f"• {k['label']}: {k['last_error'][:200]}")
        if len(failing) > 10:
            lines.append(f"…and {len(failing) - 10} more with errors.")
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def _filter(update, context, rest):
    name_filter = context.bot_data["name_filter"]
    if not rest or rest[0] == "view":
        await update.message.reply_text(f"📝 Blocked terms: {name_filter.stats()['blocked_terms']}")
    elif rest[0] == "add" and len(rest) > 1:
        term = " ".join(rest[1:])
        name_filter.add(term)
        await update.message.reply_text(f"✅ Added '{term}' to blocked names.")
    elif rest[0] == "remove" and len(rest) > 1:
        term = " ".join(rest[1:])
        ok = name_filter.remove(term)
        await update.message.reply_text("✅ Removed." if ok else "Not found.")
    elif rest[0] == "reload":
        n = name_filter.reload()
        await update.message.reply_text(f"🔄 Reloaded. {n} terms active.")
    else:
        await update.message.reply_text(HELP, parse_mode="HTML")


async def _moderation(update, context, rest):
    moderation = context.bot_data.get("channel_moderation")
    records = context.bot_data["records"]
    if moderation is None:
        await update.message.reply_text("❌ Channel moderation isn't configured on this bot.")
        return
    if not rest:
        lines = ["🛡 <b>CHANNEL MODERATION (post scanning)</b>\n"]
        if CONFIG.voting_channel:
            target = CONFIG.voting_channel
            chat_id_arg = int(target) if target.lstrip("-").isdigit() else target
            try:
                chat = await context.bot.get_chat(chat_id_arg)
                enabled = await moderation.is_moderation_enabled(chat.id)
                state = "✅ on" if enabled else "🚫 off"
                lines.append(f"• <code>bootstrap</code> ({esc(CONFIG.voting_channel)}) — {state}")
            except TelegramError:
                lines.append(f"• <code>bootstrap</code> ({esc(CONFIG.voting_channel)}) — could not resolve right now")
        channels = await records.list("CHANNEL", status="active")
        if not channels:
            lines.append("No connected channels yet.")
        for c in channels:
            enabled = await moderation.is_moderation_enabled(c.data["chat_id"])
            state = "✅ on" if enabled else "🚫 off"
            handle = c.data.get("username")
            ref = f"@{handle}" if handle else str(c.data["chat_id"])
            lines.append(f"• <code>{esc(ref)}</code> — {state}")
        lines.append(
            "\nToggle: <code>/admin moderation bootstrap on|off</code> or "
            "<code>/admin moderation &lt;chat_id|@handle&gt; on|off</code>"
        )
        await update.message.reply_text("\n".join(lines), parse_mode="HTML")
        return
    if len(rest) < 2 or rest[1].lower() not in ("on", "off"):
        await update.message.reply_text(HELP, parse_mode="HTML")
        return
    ref, choice = rest[0], rest[1].lower()
    enabled = choice == "on"
    if ref.lower() == "bootstrap":
        if not CONFIG.voting_channel:
            await update.message.reply_text("❌ No bootstrap channel is configured.")
            return
        target = CONFIG.voting_channel
        chat_id_arg = int(target) if target.lstrip("-").isdigit() else target
        try:
            chat = await context.bot.get_chat(chat_id_arg)
        except TelegramError:
            await update.message.reply_text("❌ Could not resolve the bootstrap channel right now.")
            return
        ok = await moderation.set_moderation_enabled(chat.id, enabled, is_bootstrap=True)
    else:
        chat_id_arg: int | str = int(ref) if ref.lstrip("-").isdigit() else ref
        try:
            chat = await context.bot.get_chat(chat_id_arg)
        except TelegramError:
            await update.message.reply_text(f"❌ Could not resolve '{esc(ref)}'.", parse_mode="HTML")
            return
        ok = await moderation.set_moderation_enabled(chat.id, enabled, is_bootstrap=False)
    if not ok:
        await update.message.reply_text(f"❌ '{esc(ref)}' isn't a connected/managed channel.", parse_mode="HTML")
        return
    state = "enabled ✅" if enabled else "disabled 🚫"
    await update.message.reply_text(
        f"Channel post scanning {state} for {esc(ref)}.\n\n"
        "ℹ️ This never affects the separate AI name check applied to every giveaway entry.",
        parse_mode="HTML",
    )


async def _plan(update, context, rest):
    premium: PremiumService = context.bot_data["premium_service"]
    if not rest:
        await update.message.reply_text(HELP, parse_mode="HTML")
        return
    action = rest[0]
    if action == "create":
        raw = " ".join(rest[1:])
        parts = [p.strip() for p in raw.split("|")]
        if len(parts) < 4:
            await update.message.reply_text("Usage: /admin plan create <plan_id> | <name> | <days> | <price_inr>")
            return
        plan_id, name, days_raw, price_raw = parts[:4]
        if await premium.get_plan(plan_id) is not None:
            await update.message.reply_text(
                f"❌ A plan with id '{esc(plan_id)}' already exists. Remove it first "
                f"(<code>/admin plan remove {esc(plan_id)}</code>) or choose a different id.",
                parse_mode="HTML",
            )
            return
        try:
            days, price = int(days_raw), int(price_raw)
        except ValueError:
            await update.message.reply_text("❌ days and price_inr must be numbers.")
            return
        await premium.create_plan(update.effective_user.id, plan_id, name, days, price)
        await update.message.reply_text(f"✅ Plan '{name}' created: ₹{price} / {days} days.")
    elif action == "list":
        plans = await premium.list_all_plans()
        if not plans:
            await update.message.reply_text("No Premium plans configured yet. Add one with /admin plan create.")
            return
        lines = ["💎 <b>PREMIUM PLANS</b>\n"]
        for p in plans:
            status = "✅ active" if p.data.get("active") else "🚫 removed"
            lines.append(
                f"• <code>{esc(p.data.get('plan_id'))}</code> — {esc(p.data.get('name'))} "
                f"— ₹{p.data.get('price_inr')} / {p.data.get('duration_days')} days — {status}"
            )
        lines.append("\nRemove one: <code>/admin plan remove &lt;plan_id&gt;</code>")
        await update.message.reply_text("\n".join(lines), parse_mode="HTML")
    elif action == "remove":
        if len(rest) < 2:
            await update.message.reply_text("Usage: /admin plan remove <plan_id>")
            return
        plan_id = rest[1]
        plan = await premium.get_plan(plan_id)
        if plan is None:
            await update.message.reply_text(f"❌ No plan found with id '{esc(plan_id)}'.", parse_mode="HTML")
            return
        if not plan.data.get("active"):
            await update.message.reply_text(f"ℹ️ Plan '{esc(plan_id)}' is already removed.", parse_mode="HTML")
            return
        await premium.remove_plan(update.effective_user.id, plan_id)
        await update.message.reply_text(
            f"✅ Plan '{esc(plan_id)}' removed — it will no longer appear in /plans. "
            f"Anyone already on it keeps their remaining time.",
            parse_mode="HTML",
        )
    else:
        await update.message.reply_text(HELP, parse_mode="HTML")


async def _premium(update, context, rest):
    premium: PremiumService = context.bot_data["premium_service"]
    if len(rest) < 2:
        await update.message.reply_text(HELP, parse_mode="HTML")
        return
    action = rest[0]
    try:
        user_id = int(rest[1])
    except ValueError:
        await update.message.reply_text("❌ user_id must be numeric.")
        return
    if action == "grant":
        if len(rest) < 3:
            await update.message.reply_text("Usage: /admin premium grant <user_id> <days>")
            return
        try:
            days = int(rest[2])
        except ValueError:
            await update.message.reply_text("❌ days must be numeric.")
            return
        _, prev, new = await premium.activate_or_extend(user_id, update.effective_user.id, days, source="owner_grant")
        await update.message.reply_text(f"✅ Granted {days} days. New expiry: {fmt_time(new)}")
    elif action == "revoke":
        await premium.revoke(user_id, update.effective_user.id, reason="owner_revoke")
        await update.message.reply_text("✅ Premium revoked.")
    else:
        await update.message.reply_text(HELP, parse_mode="HTML")


async def _payadmin(update, context, rest):
    if not CONFIG.payments_enabled:
        await update.message.reply_text("💳 Payment Admin controls are disabled while payments are OFF.")
        return
    permissions: Permissions = context.bot_data["permissions"]
    if len(rest) < 2:
        await update.message.reply_text(HELP, parse_mode="HTML")
        return
    action, user_id_raw = rest[0], rest[1]
    try:
        user_id = int(user_id_raw)
    except ValueError:
        await update.message.reply_text("❌ user_id must be numeric.")
        return
    if action == "add":
        permissions.grant_payment_admin(user_id)
        await permissions.persist_payment_admin_grant(user_id)
        await context.bot_data["audit_service"].log("payment_admin_granted", update.effective_user.id, details={"user_id": user_id})
        await update.message.reply_text(f"✅ {user_id} is now a Payment Admin.")
    elif action == "remove":
        permissions.revoke_payment_admin(user_id)
        await permissions.persist_payment_admin_revoke(user_id)
        await context.bot_data["audit_service"].log("payment_admin_revoked", update.effective_user.id, details={"user_id": user_id})
        await update.message.reply_text(f"✅ {user_id} removed as Payment Admin.")
    else:
        await update.message.reply_text(HELP, parse_mode="HTML")


async def _admins(update, context, rest):
    permissions: Permissions = context.bot_data["permissions"]
    actor_id = update.effective_user.id
    if not rest:
        await update.message.reply_text(HELP, parse_mode="HTML")
        return
    action = rest[0].lower()
    if action == "list":
        lines = [
            "👑 <b>ADMIN LIST</b>\n",
            f"👑 <code>{CONFIG.owner_id}</code> — Main Admin (permanent, from code/env)",
        ]
        for uid in sorted(permissions.bot_admin_ids):
            lines.append(f"🛡 <code>{uid}</code> — Admin")
        if not permissions.bot_admin_ids:
            lines.append("\n(No additional admins granted yet — use /admin admins add <user_id>.)")
        await update.message.reply_text("\n".join(lines), parse_mode="HTML")
        return
    if not permissions.is_owner(actor_id):
        await update.message.reply_text("❌ Only the main admin can manage the admin list.")
        return
    if len(rest) < 2:
        await update.message.reply_text(HELP, parse_mode="HTML")
        return
    try:
        user_id = int(rest[1])
    except ValueError:
        await update.message.reply_text("❌ user_id must be numeric.")
        return
    audit: AuditService = context.bot_data["audit_service"]
    if action == "add":
        if permissions.is_owner(user_id):
            await update.message.reply_text("ℹ️ That's already the main admin.")
            return
        permissions.grant_bot_admin(user_id)
        await permissions.persist_bot_admin_grant(user_id)
        await audit.log("bot_admin_granted", actor_id, details={"user_id": user_id})
        await update.message.reply_text(f"✅ {user_id} can now use /admin.")
    elif action == "remove":
        if permissions.is_owner(user_id):
            await update.message.reply_text("❌ The main admin cannot be removed.")
            return
        permissions.revoke_bot_admin(user_id)
        await permissions.persist_bot_admin_revoke(user_id)
        await audit.log("bot_admin_revoked", actor_id, details={"user_id": user_id})
        await update.message.reply_text(f"✅ {user_id} can no longer use /admin.")
    else:
        await update.message.reply_text(HELP, parse_mode="HTML")


async def _audit(update, context):
    audit: AuditService = context.bot_data["audit_service"]
    logs = await audit.global_log(limit=15)
    if not logs:
        await update.message.reply_text("No audit events yet.")
        return
    lines = ["📜 <b>RECENT AUDIT EVENTS</b>\n"]
    for a in reversed(logs):
        lines.append(f"• {fmt_time(a.created_at)} — {a.data.get('action')} (actor {a.data.get('actor_id')})")
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def _security_audit(update, context):
    audit: AuditService = context.bot_data["audit_service"]
    logs = await audit.security_log(limit=25)
    if not logs:
        await update.message.reply_text("No security/admin events recorded yet.")
        return
    lines = ["🔐 <b>SECURITY & ADMIN AUDIT</b>\n"]
    for rec in reversed(logs):
        action = esc(rec.data.get("action", "unknown"))
        actor = rec.data.get("actor_id", "—")
        giveaway_id = rec.data.get("giveaway_id")
        suffix = f" · giveaway <code>{esc(giveaway_id)}</code>" if giveaway_id else ""
        lines.append(f"• {fmt_time(rec.created_at)} — <b>{action}</b> · actor <code>{esc(actor)}</code>{suffix}")
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def _moderation_review_dashboard(update, context):
    records = context.bot_data["records"]
    pending = await records.list("PARTICIPANT", status="pending_review")
    pending = sorted(pending, key=lambda rec: rec.created_at, reverse=True)
    if not pending:
        await update.message.reply_text("🛡 <b>MODERATION REVIEW</b>\n\nNo pending participant entries.", parse_mode="HTML")
        return
    await update.message.reply_text(
        f"🛡 <b>MODERATION REVIEW</b>\n\nPending entries: <b>{len(pending)}</b>\n"
        "Submitted names are hidden in this global dashboard. Use the assigned giveaway review chat for full review context.",
        parse_mode="HTML",
    )
    for rec in pending[:10]:
        giveaway = await records.get(rec.data.get("giveaway_id", ""))
        title = giveaway.data.get("title", "Unknown giveaway") if giveaway else "Unknown giveaway"
        card = (
            "🛡 <b>ENTRY NEEDS REVIEW</b>\n\n"
            f"🎁 Giveaway: <b>{esc(title)}</b>\n"
            f"🧾 Giveaway ID: <code>{esc(rec.data.get('giveaway_id', ''))}</code>\n"
            f"📄 Entry: <code>{esc(rec.id)}</code>\n"
            "📝 Submitted display name: [hidden in global admin dashboard]"
        )
        await update.message.reply_text(card, parse_mode="HTML", reply_markup=review_buttons(rec.id))


async def _analytics_dashboard(update, context, rest):
    days = 30
    if rest:
        try:
            days = max(1, min(365, int(rest[0])))
        except ValueError:
            await update.message.reply_text("Usage: /admin analytics [1-365 days]")
            return
    analytics: AnalyticsService = context.bot_data["analytics"]
    stats = await analytics.global_analytics(days)
    lines = [
        f"📊 <b>GIVEAWAY ANALYTICS — LAST {stats['days']} DAYS</b>\n",
        f"Giveaways: <b>{stats['giveaways']}</b> (active {stats['active_giveaways']} · ended {stats['ended_giveaways']})",
        f"Participants: <b>{stats['participants']}</b> (approved {stats['approved_participants']} · pending {stats['pending_participants']} · rejected {stats['rejected_participants']})",
        f"Votes: <b>{stats['valid_votes']}</b> valid · {stats['deducted_votes']} deducted · {stats['manual_votes']} manual",
        "\n<b>Top giveaways</b>",
    ]
    if not stats["top_giveaways"]:
        lines.append("No giveaway activity in this period.")
    for row in stats["top_giveaways"]:
        lines.append(f"• {esc(row['title'])} — {row['valid_votes']} votes · {row['participants']} participants · {esc(row['state'])}")
    lines.append("\nUse <code>/admin analytics 7</code> for the last 7 days or a value up to 365.")
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def _health_dashboard(update, context):
    monitor = context.bot_data.get("health_monitor")
    if monitor is None:
        await update.message.reply_text("VPS health monitoring is disabled or not configured.")
        return
    metrics = monitor.snapshot()
    memory = "n/a" if metrics["memory_percent"] is None else f"{metrics['memory_percent']}%"
    load = "n/a" if metrics["load_per_core"] is None else str(metrics["load_per_core"])
    lines = [
        "🖥 <b>VPS HEALTH</b>\n",
        f"Memory used: <b>{memory}</b>",
        f"Disk used: <b>{metrics['disk_percent']}%</b>",
        f"Disk free: <b>{metrics['disk_free_bytes'] // (1024 ** 3)} GiB</b>",
        f"Load per CPU core: <b>{load}</b>",
        f"CPU cores: <b>{metrics['cpu_count']}</b>",
        f"Alerts: <b>{', '.join(metrics['alerts']) if metrics['alerts'] else 'none'}</b>",
    ]
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def _backup_dashboard(update, context, rest):
    backup = context.bot_data.get("backup_service")
    if backup is None:
        await update.message.reply_text("Encrypted backup service is not initialized.")
        return
    status = backup.status()
    if rest and rest[0].lower() == "now":
        if not backup.enabled:
            await update.message.reply_text(
                "🔐 Encrypted backups are not enabled. Set BACKUP_ENCRYPTION_KEY in .env first. "
                "Generate one with: <code>python -c \\"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\\"</code>",
                parse_mode="HTML",
            )
            return
        try:
            result = await backup.create_backup(upload_to_telegram=True)
            await context.bot_data["audit_service"].log(
                "backup_created", update.effective_user.id,
                details={"filename": result["filename"], "remote_uploaded": result["remote_uploaded"]},
            )
            await update.message.reply_text(
                f"✅ Encrypted backup created: <code>{esc(result['filename'])}</code>\n"
                f"Telegram storage copy: {'uploaded' if result['remote_uploaded'] else 'not uploaded'}\n"
                "Keep the encryption key somewhere safe outside this VPS.",
                parse_mode="HTML",
            )
        except Exception as exc:
            await update.message.reply_text(f"❌ Backup failed: {esc(type(exc).__name__)}")
        return
    state = "✅ enabled" if status["enabled"] else f"🚫 disabled ({esc(status['reason'] or 'not configured')})"
    await update.message.reply_text(
        "🔐 <b>ENCRYPTED BACKUP</b>\n\n"
        f"Status: {state}\nBackups on disk: {status['backup_count']}\n"
        f"Latest: {esc(status['latest_backup'] or 'none')}\n"
        f"Directory: <code>{esc(status['backup_dir'])}</code>\n\n"
        "Create one now: <code>/admin backup now</code>\n"
        "The encrypted copy is also uploaded to the private storage chat when Telegram accepts it.",
        parse_mode="HTML",
    )


async def _maintenance_toggle(update, context, rest):
    permissions: Permissions = context.bot_data["permissions"]
    if not permissions.is_owner(update.effective_user.id):
        await update.message.reply_text("❌ Only the main owner can change maintenance mode.")
        return
    settings = context.bot_data.get("bot_settings")
    if settings is None:
        await update.message.reply_text("Bot settings are not ready yet.")
        return
    if not rest:
        state = "ON" if settings.maintenance_enabled else "OFF"
        await update.message.reply_text(f"Maintenance mode is currently {state}. Use /admin maintenance on|off.")
        return
    choice = rest[0].lower()
    if choice not in {"on", "off"}:
        await update.message.reply_text("Usage: /admin maintenance on|off")
        return
    enabled = choice == "on"
    await settings.set_maintenance_enabled(enabled)
    await context.bot_data["audit_service"].log(
        "maintenance_mode_enabled" if enabled else "maintenance_mode_disabled",
        update.effective_user.id,
    )
    await update.message.reply_text(
        "🛠 Maintenance mode is now ON. Non-admin private interactions are paused."
        if enabled else "✅ Maintenance mode is OFF. User interactions have resumed."
    )


async def _transactions(update, context, rest):
    if not CONFIG.payments_enabled:
        await update.message.reply_text("💳 Payments are disabled. No new transactions can be submitted or reviewed.")
        return
    payment_service = context.bot_data["payment_service"]
    records = context.bot_data["records"]
    if rest and rest[0] == "user" and len(rest) > 1:
        try:
            user_id = int(rest[1])
        except ValueError:
            await update.message.reply_text("❌ user_id must be numeric.")
            return
        history = await payment_service.user_history(user_id)
        if not history:
            await update.message.reply_text(f"No transactions for user {user_id}.")
            return
        lines = [f"💰 <b>TRANSACTIONS — user {user_id}</b>\n"]
        for p in sorted(history, key=lambda r: r.created_at):
            lines.append(f"• {fmt_time(p.created_at)} — {p.data.get('plan_id')} — ₹{p.data.get('amount_inr')} — {p.status.upper()}")
        await update.message.reply_text("\n".join(lines), parse_mode="HTML")
        return
    if rest and rest[0] == "ref" and len(rest) > 1:
        reference = " ".join(rest[1:])
        matches = await records.find("PREMIUM_PAYMENT", reference=reference)
        if not matches:
            await update.message.reply_text(f"No payment found with reference '{reference}'.")
            return
        lines = [f"🔎 <b>PAYMENTS matching '{reference}'</b>\n"]
        for p in matches:
            lines.append(f"• user {p.data.get('user_id')} — ₹{p.data.get('amount_inr')} — {p.status.upper()} — {fmt_time(p.created_at)}")
        await update.message.reply_text("\n".join(lines), parse_mode="HTML")
        return

    all_payments = await records.list("PREMIUM_PAYMENT")
    pending = [p for p in all_payments if p.status == "pending"]
    approved = [p for p in all_payments if p.status == "approved"]
    rejected = [p for p in all_payments if p.status == "rejected"]
    total_verified_inr = sum(p.data.get("amount_inr", 0) for p in approved)
    plan_counts: dict[str, int] = {}
    for p in approved:
        plan_id = p.data.get("plan_id", "unknown")
        plan_counts[plan_id] = plan_counts.get(plan_id, 0) + 1
    popular = sorted(plan_counts.items(), key=lambda kv: kv[1], reverse=True)[:5]
    renewals = await records.list("PREMIUM_TRANSACTION")
    renewal_count = sum(1 for t in renewals if t.data.get("previous_expiry"))
    lines = [
        "💰 <b>TRANSACTIONS</b>\n",
        f"Pending: {len(pending)}",
        f"Approved: {len(approved)}",
        f"Rejected: {len(rejected)}",
        f"Total verified: ₹{total_verified_inr}",
        f"Renewals: {renewal_count}",
        "",
        "Popular plans:",
    ]
    for plan_id, count in popular:
        lines.append(f"  • {plan_id}: {count}")
    lines.append("")
    lines.append("Search: <code>/admin transactions user &lt;id&gt;</code> or <code>/admin transactions ref &lt;reference&gt;</code>")
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def _get_or_build_lookup_service(context) -> VoterLookupService:
    service = context.bot_data.get("voter_lookup_service")
    if service is not None:
        return service
    return VoterLookupService(context.bot_data["records"])


async def _render_voter_lookup(user_id: int, page: int, context) -> tuple[str, InlineKeyboardMarkup | None]:
    lookup = await _get_or_build_lookup_service(context)
    profile = await lookup.lookup(user_id)
    if profile is None:
        return user_not_found_text(user_id), None
    total_pages = max(1, (len(profile["history"]) + USER_LOOKUP_PAGE_SIZE - 1) // USER_LOOKUP_PAGE_SIZE)
    page = max(1, min(page, total_pages))
    return user_voting_details_text(profile, page, total_pages), user_voting_details_keyboard(user_id, page, total_pages)


async def _voters(update, context, rest):
    if not rest:
        clear_awaiting_states(context.user_data)
        context.user_data["awaiting_user_vote_lookup"] = True
        await update.message.reply_text(
            "✏️ Send the <b>Telegram User ID</b> to look up their voting history "
            "across every giveaway, or use <code>/admin voters &lt;user_id&gt;</code>.",
            parse_mode="HTML",
        )
        return
    ok, user_id, _err = validate_telegram_id(rest[0])
    if not ok:
        await update.message.reply_text(invalid_user_id_text(), parse_mode="HTML")
        return
    text, keyboard = await _render_voter_lookup(user_id, page=1, context=context)
    await update.message.reply_text(text, parse_mode="HTML", reply_markup=keyboard)


async def handle_user_vote_lookup_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if not context.user_data.get("awaiting_user_vote_lookup"):
        return False
    permissions: Permissions = context.bot_data["permissions"]
    if not permissions.is_bot_admin(update.effective_user.id):
        context.user_data.pop("awaiting_user_vote_lookup", None)
        return False
    ok, user_id, _err = validate_telegram_id(update.message.text)
    if not ok:
        await update.message.reply_text(f"{invalid_user_id_text()} Try again.", parse_mode="HTML")
        return True
    context.user_data.pop("awaiting_user_vote_lookup", None)
    text, keyboard = await _render_voter_lookup(user_id, page=1, context=context)
    await update.message.reply_text(text, parse_mode="HTML", reply_markup=keyboard)
    return True


async def voter_lookup_start_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    permissions: Permissions = context.bot_data["permissions"]
    if not permissions.is_bot_admin(update.effective_user.id):
        await query.answer("❌ Not authorized.", show_alert=True)
        return
    clear_awaiting_states(context.user_data)
    context.user_data["awaiting_user_vote_lookup"] = True
    await safe_edit(
        query,
        "✏️ Send the <b>Telegram User ID</b> to look up their voting history across every giveaway.",
        parse_mode="HTML",
        reply_markup=user_lookup_start_keyboard(),
    )
    await query.answer()


async def voter_lookup_page_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    permissions: Permissions = context.bot_data["permissions"]
    if not permissions.is_bot_admin(update.effective_user.id):
        await query.answer("❌ Not authorized.", show_alert=True)
        return
    _, args = decode(query.data)
    try:
        user_id = int(args[0])
        page = int(args[1]) if len(args) > 1 else 1
    except (IndexError, ValueError):
        await query.answer("Unknown request.", show_alert=True)
        return
    text, keyboard = await _render_voter_lookup(user_id, page=page, context=context)
    await safe_edit(query, text, parse_mode="HTML", reply_markup=keyboard)
    await query.answer()


async def _banner_start(update, context):
    clear_awaiting_states(context.user_data)
    context.user_data["awaiting_banner_photo"] = True
    await update.message.reply_text("📸 Send the banner photo now — it becomes the image shown on /start for everyone.")


async def handle_banner_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if not context.user_data.get("awaiting_banner_photo"):
        return False
    permissions: Permissions = context.bot_data["permissions"]
    if not permissions.is_bot_admin(update.effective_user.id):
        context.user_data.pop("awaiting_banner_photo", None)
        return False
    file_id = update.message.photo[-1].file_id
    records = context.bot_data["records"]
    existing = await records.find_one("CONFIG", key="welcome_banner")
    if existing:
        await records.update(existing.id, data={"file_id": file_id})
    else:
        await records.save("CONFIG", {"key": "welcome_banner", "file_id": file_id})
    context.user_data.pop("awaiting_banner_photo", None)
    await update.message.reply_text("✅ Welcome banner updated. Try /start to see it.")
    return True


async def _paymentqr_start(update, context):
    if not CONFIG.payments_enabled:
        await update.message.reply_text("💳 Payment QR setup is disabled while payments are OFF.")
        return
    clear_awaiting_states(context.user_data)
    context.user_data["awaiting_payment_qr_photo"] = True
    await update.message.reply_text(
        "📸 Send the payment QR code photo now — it will be shown to everyone buying Premium."
    )


async def handle_payment_qr_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if not CONFIG.payments_enabled:
        context.user_data.pop("awaiting_payment_qr_photo", None)
        return False
    if not context.user_data.get("awaiting_payment_qr_photo"):
        return False
    permissions: Permissions = context.bot_data["permissions"]
    if not permissions.is_bot_admin(update.effective_user.id):
        context.user_data.pop("awaiting_payment_qr_photo", None)
        return False
    file_id = update.message.photo[-1].file_id
    records = context.bot_data["records"]
    existing = await records.find_one("CONFIG", key="payment_qr")
    if existing:
        await records.update(existing.id, data={"file_id": file_id})
    else:
        await records.save("CONFIG", {"key": "payment_qr", "file_id": file_id})
    context.user_data.pop("awaiting_payment_qr_photo", None)
    await update.message.reply_text("✅ Payment QR updated. It will now show at checkout.")
    return True


_BROADCAST_SEND_DELAY = 0.05


async def broadcast_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != CONFIG.owner_id:
        await update.message.reply_text("❌ Unknown command.")
        return
    target = update.message.reply_to_message
    if target is None:
        await update.message.reply_text(
            "📢 Send or forward a message first, then reply to it with /broadcast. "
            "It will be copied by private DM to users who have started the bot."
        )
        return
    records = context.bot_data["records"]
    audit: AuditService = context.bot_data["audit_service"]
    users = await records.list("BOT_USER")
    user_ids = sorted({u.data["user_id"] for u in users if u.data.get("user_id")})
    if not user_ids:
        await update.message.reply_text("No recorded users to broadcast to yet.")
        return
    status = await update.message.reply_text(f"📢 Broadcasting to {len(user_ids)} user(s)... 0 sent so far.")
    sent = 0
    blocked = 0
    other_failed = 0
    for i, uid in enumerate(user_ids, start=1):
        for attempt in range(2):
            try:
                await context.bot.copy_message(
                    chat_id=uid, from_chat_id=target.chat_id, message_id=target.message_id,
                )
                sent += 1
                break
            except RetryAfter as e:
                await asyncio.sleep(e.retry_after + 0.5)
                continue
            except Forbidden:
                blocked += 1
                break
            except (BadRequest, TelegramError):
                other_failed += 1
                break
        if i % 25 == 0 or i == len(user_ids):
            try:
                await status.edit_text(
                    f"📢 Broadcasting to {len(user_ids)} user(s)... {sent} sent so far ({i}/{len(user_ids)})."
                )
            except TelegramError:
                pass
        await asyncio.sleep(_BROADCAST_SEND_DELAY)
    await status.edit_text(
        "📢 <b>BROADCAST COMPLETE</b>\n\n"
        f"✅ Delivered: {sent}\n"
        f"🚫 Blocked/unreachable: {blocked}\n"
        f"❌ Other failures: {other_failed}\n"
        f"👥 Total recorded users: {len(user_ids)}",
        parse_mode="HTML",
    )
    await audit.log(
        "broadcast_sent", update.effective_user.id,
        details={"sent": sent, "blocked": blocked, "other_failed": other_failed, "total": len(user_ids)},
    )

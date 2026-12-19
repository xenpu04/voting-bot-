"""
main.py
Application entry point. Builds the PTB Application, constructs every
service with its dependencies, registers handlers, restores storage state,
and starts polling.
"""
from __future__ import annotations
import asyncio
import logging

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest, Forbidden, NetworkError, TimedOut
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    filters,
    ContextTypes,
    TypeHandler,
    ApplicationHandlerStop,
    AIORateLimiter,
    ChatMemberHandler,
)
from telegram.request import HTTPXRequest

from services.user_update_processor import UserKeyedUpdateProcessor

from config import CONFIG
from utils.logging import setup_logging
from utils.helpers import USER_FACING_ERROR
from utils.formatting import esc, set_bot_username
from utils import premium_emoji
from utils.emoji_bot import PremiumEmojiBot, set_outbound_name_filter

from storage.telegram_storage import TelegramStorage
from storage.record_manager import RecordManager
from storage.recovery import safe_boot, ensure_active_giveaway_restore, ActiveGiveawayRestoreRequired
from storage.cache import RateLimiter

from services.api_pool import ApiKeyPool, is_valid_groq_key_format
from services.ai_moderation import AiModerationService
from services.image_moderation import ImageModerationService
from services.name_filter import NameFilter
from services.moderation_pipeline import ModerationPipeline
from services.audit_service import AuditService
from services.giveaway_service import GiveawayService
from services.participant_service import ParticipantService
from services.vote_service import VoteService
from services.membership_service import MembershipService
from services.anti_abuse import AntiAbuseService
from services.leaderboard import LeaderboardService
from services.winner_service import WinnerService
from services.premium_service import PremiumService
from services.payment_service import PaymentService
from services.notification_service import NotificationService
from services.moderation_event_notifier import ModerationEventNotifier
from services.analytics import AnalyticsService
from services.export_service import ExportService
from services.contestant_service import ContestantService
from services.channel_moderation_service import ChannelModerationService
from services.channel_service import ChannelService
from services.giveaway_host_channel_service import GiveawayHostChannelService
from services.cleanup_service import CleanupService
from services.voter_lookup_service import VoterLookupService
from services.background_tasks import register_jobs
from services.backup_service import BackupService
from services.health_monitor import HealthMonitorService
from services.creator_sync import CreatorSyncService
from services.user_ban_service import PersistentUserBanService
from storage.release_state import (
    DEFAULT_RELEASE_STATE_PATH,
    ReleaseStateError,
    verify_release_state,
    write_release_state,
)

from security.ban_guard import persistent_user_ban_guard

from security.permissions import Permissions
from services.bot_settings import BotSettingsService
from services.community_service import CommunityService

from handlers.start import (
    start_cmd, home_callback, giveaways_menu_callback, profile_menu_callback,
    check_membership_callback, ownercheck_cmd, stop_broadcast_cmd, start_broadcast_cmd,
)
from handlers.community import community_action_callback, community_credit_request_callback
from handlers.chat_tracking import track_my_chat_member, track_chat_member
from handlers.giveaway import my_giveaways_cmd
from handlers.giveaway_wizard import (
    start_wizard, host_channel_selected_callback,
    start_giveaway_host_channel_input_callback, cancel_giveaway_host_channel_input_callback,
    handle_giveaway_host_channel_input_text,
    join_channel_same_callback, join_channel_selected_callback,
    giveaway_setup_mode_callback, self_vote_setting_callback, giveaway_skip_callback,
    giveaway_back_callback, giveaway_back_join_channel_callback,
    multi_vote_setting_callback, handle_giveaway_details_text, cancel_giveaway_setup,
)
from handlers.participant import join_cmd, handle_free_text, resubmit_callback, check_giveaway_membership_callback
from handlers.moderation import review_callback, photo_review_callback
from handlers.channel_moderation import channel_post_handler
from handlers.channel import (
    channels_menu_callback, add_channel_start_callback, select_channel_callback,
    handle_channel_input_text, remove_channel_start_callback, remove_channel_confirm_callback,
    channels_cmd,
)
from handlers.voting import publish_cmd, vote_callback, vote_confirm_callback, vote_membership_check_callback
from handlers.host import (
    dashboard_cmd, addvote_cmd, removevote_cmd, undo_cmd, end_cmd, export_cmd, votingdetails_cmd,
    tie_pick_callback, tie_confirm_callback, dashboard_action_callback, imageprotection_cmd,
    handle_disqualify_id_text,
)
from handlers.pickers import (
    giveaways_menu_action_callback, giveaway_selected_callback, participant_selected_callback,
    handle_custom_vote_amount_text,
)
from handlers.leaderboard import leaderboard_cmd
from handlers.participant_leaderboard import (
    my_participation_callback, participant_entries_page_callback,
    participant_leaderboard_callback, participant_voters_callback,
)
from handlers.premium import (
    premium_menu_cmd, premium_menu_callback, plans_cmd, plan_selected_callback, payment_done_callback,
)
from handlers.payment import handle_payment_reference_text, handle_payment_screenshot_photo, payment_review_callback
from handlers.owner import (
    admin_cmd, broadcast_cmd, handle_banner_photo, handle_payment_qr_photo,
    handle_user_vote_lookup_text, voter_lookup_start_callback, voter_lookup_page_callback,
    premium_emoji_toggle_callback, restore_backup_document,
    owner_panel_callback, owner_panel_action_callback,
    owner_user_access_action_callback, owner_user_access_cancel_callback,
    handle_owner_user_access_text,
)
from handlers.admin import payments_cmd
from handlers.image_protection import submitphoto_cmd, handle_photo_message

logger = logging.getLogger("main")


async def post_init(application: Application) -> None:
    """Runs once after the bot connects, before polling starts (spec section 5)."""
    bot = application.bot
    # Initialize the deterministic outbound content guard before any startup
    # notification can be sent. It is local-only and does not need Groq.
    name_filter = NameFilter()
    set_outbound_name_filter(name_filter)
    set_bot_username(getattr(bot, "username", None))  # card header links to the bot
    storage = TelegramStorage(bot, CONFIG.storage_chat_id)
    storage.start()  # background writer: keeps Telegram audit writes off the hot path (see storage/telegram_storage.py)

    async def notify_owner(text: str) -> None:
        try:
            await bot.send_message(chat_id=CONFIG.owner_id, text=text)
        except Exception:
            logger.warning("Could not notify owner during boot.")

    backup_service = BackupService(
        bot=bot,
        storage_chat_id=CONFIG.storage_chat_id,
        encryption_key=CONFIG.backup_encryption_key,
        backup_dir=CONFIG.backup_dir,
        retention_count=CONFIG.backup_retention_count,
    )
    recovery_result = await safe_boot(storage, owner_notifier=notify_owner, backup_service=backup_service)

    records = RecordManager(storage)
    user_ban_service = PersistentUserBanService(records, exempt_user_ids={CONFIG.owner_id})
    restored_user_bans = await user_ban_service.load()
    bot_settings = BotSettingsService(records)
    await bot_settings.load()  # restore the persisted Premium Emoji ON/OFF preference
    audit = AuditService(records)
    if recovery_result.get("backup_restored"):
        await audit.log(
            "backup_restored", 0,
            details={"records_restored": recovery_result.get("backup_records", 0)},
        )
    elif recovery_result.get("backup_restore_error"):
        await audit.log(
            "backup_restore_failed", 0,
            details={"error_type": recovery_result.get("backup_restore_error")},
        )
    permissions = Permissions(bot, records)
    community_service = CommunityService(records, audit)
    await permissions.load_payment_admins()  # restore owner-granted roles after a restart
    await permissions.load_bot_admins()  # same, for owner-granted /admin access (see security/permissions.py)

    pool = ApiKeyPool(
        CONFIG.groq_api_keys,
        provider_name="Groq",
        format_check=is_valid_groq_key_format,
        format_hint="'gsk_...'",
    )
    if not pool.has_keys():
        logger.error(
            "Automatic participant-name moderation is disabled: no non-empty GROQ_API_KEY value was loaded."
        )
        await notify_owner(
            "⚠️ <b>AUTOMATIC NAME APPROVAL IS DISABLED</b>\n\n"
            "This Bot deployment has no usable Groq API key loaded. New entries will remain in "
            "manual review or the retry queue instead of receiving an automatic AI verdict. "
            "Add a valid, non-empty <code>GROQ_API_KEY_1</code> value in Railway Variables "
            "for this environment, then restart the Bot. Queued capacity/configuration entries "
            "will be checked again automatically."
        )
    ai = AiModerationService(pool)
    image_moderation = ImageModerationService(bot, pool, client_factory=ai.client_for_key)
    pipeline = ModerationPipeline(name_filter, ai)

    giveaway_service = GiveawayService(records, audit)
    participant_service = ParticipantService(records, audit, pipeline)
    vote_service = VoteService(records, audit)
    membership_service = MembershipService(bot)
    anti_abuse = AntiAbuseService()
    leaderboard = LeaderboardService(records)
    winner_service = WinnerService(records, audit)
    creator_sync = CreatorSyncService(
        api_url=CONFIG.creator_api_url,
        ingest_key=CONFIG.creator_event_ingest_key,
        db_path=CONFIG.creator_outbox_path,
    )
    premium_service = PremiumService(records, audit, creator_sync=creator_sync)
    payment_service = PaymentService(records, audit, premium_service)
    notifications = NotificationService(bot)
    moderation_event_notifier = ModerationEventNotifier(
        bot, CONFIG.owner_id, CONFIG.moderation_log_chat_id, CONFIG.display_timezone
    )
    analytics = AnalyticsService(records)
    export_service = ExportService(records)
    contestant_service = ContestantService(records, giveaway_service, participant_service)
    channel_moderation = ChannelModerationService(
        records, name_filter, ai, CONFIG.moderation_alert_chat_id,
        image_moderation=image_moderation, premium_service=premium_service,
    )
    channel_service = ChannelService(bot, records, audit)
    giveaway_host_channel_service = GiveawayHostChannelService(bot, records, audit)
    cleanup_service = CleanupService(records)
    voter_lookup_service = VoterLookupService(records)
    await creator_sync.start()
    synced_premium_accounts = await premium_service.sync_all_accounts_to_creator()
    if synced_premium_accounts:
        logger.info("Queued %s Bot Premium entitlement projections for Creator.", synced_premium_accounts)
    health_monitor = HealthMonitorService(
        bot=bot,
        owner_id=CONFIG.owner_id,
        memory_threshold=CONFIG.health_memory_percent_threshold,
        disk_threshold=CONFIG.health_disk_percent_threshold,
        cpu_pressure_percent_threshold=CONFIG.health_cpu_pressure_percent_threshold,
        alert_cooldown_seconds=CONFIG.health_alert_cooldown_seconds,
    ) if CONFIG.health_monitor_enabled else None

    application.bot_data.update({
        "storage": storage,
        "records": records,
        "user_ban_service": user_ban_service,
        "bot_settings": bot_settings,
        "audit_service": audit,
        "permissions": permissions,
        "community_service": community_service,
        "api_pool": pool,
        "ai_moderation": ai,
        "image_moderation": image_moderation,
        "name_filter": name_filter,
        "moderation_pipeline": pipeline,
        "giveaway_service": giveaway_service,
        "participant_service": participant_service,
        "vote_service": vote_service,
        "membership_service": membership_service,
        "anti_abuse": anti_abuse,
        "leaderboard": leaderboard,
        "winner_service": winner_service,
        "premium_service": premium_service,
        "payment_service": payment_service,
        "notifications": notifications,
        "moderation_event_notifier": moderation_event_notifier,
        "analytics": analytics,
        "export_service": export_service,
        "contestant_service": contestant_service,
        "channel_moderation": channel_moderation,
        "channel_service": channel_service,
        "giveaway_host_channel_service": giveaway_host_channel_service,
        "cleanup_service": cleanup_service,
        "voter_lookup_service": voter_lookup_service,
        "backup_service": backup_service,
        "health_monitor": health_monitor,
        "creator_sync": creator_sync,
        "owner_id": CONFIG.owner_id,
    })

    active_giveaways = await giveaway_service.list_active()
    # Older releases could create multiple active campaigns in one channel
    # when numeric/string chat IDs did not compare equally. Never end any of
    # those campaigns automatically; make the overlap visible to the Owner.
    try:
        channel_conflicts = await giveaway_service.active_channel_conflicts()
        if channel_conflicts:
            conflict_lines = []
            for channel_id, campaigns in sorted(channel_conflicts.items()):
                conflict_lines.append(f"Channel <code>{esc(channel_id)}</code>:")
                for campaign in campaigns:
                    conflict_lines.append(
                        f"• {esc(campaign.data.get('title') or 'Giveaway')} · "
                        f"host <code>{esc(campaign.data.get('host_id'))}</code> · "
                        f"giveaway <code>{esc(campaign.id)}</code>"
                    )
            await notify_owner(
                "⚠️ <b>MULTIPLE ACTIVE GIVEAWAYS SHARE A HOSTING CHANNEL</b>\n\n"
                + "\n".join(conflict_lines)
                + "\n\nNo campaigns were ended automatically. Review the host/channel assignments "
                "and end only the campaign(s) you no longer want running."
            )
    except Exception:
        logger.exception("Could not check for overlapping active giveaway destinations.")
    try:
        ownership_conflicts = await giveaway_service.active_host_channel_ownership_conflicts()
        if ownership_conflicts:
            ownership_lines = [
                "⚠️ <b>GIVEAWAY HOST/CHANNEL OWNER MISMATCH</b>",
                "",
            ]
            for item in ownership_conflicts:
                ownership_lines.append(
                    f"• <code>{esc(item['giveaway_id'])}</code> · channel "
                    f"<code>{esc(item['channel_id'])}</code> · host "
                    f"<code>{item['host_id']}</code> · channel owner "
                    f"<code>{esc(item['channel_owner_id'] if item['channel_owner_id'] is not None else 'missing')}</code>"
                )
            ownership_lines.extend([
                "",
                "No campaigns were changed. Use <code>/admin giveaways</code> for the complete read-only audit.",
            ])
            await notify_owner("\n".join(ownership_lines))
    except Exception:
        logger.exception("Could not audit active giveaway host/channel ownership.")

    # Reconcile already-running Bot giveaways after a Creator deployment.
    # Telegram storage remains authoritative; this only rebuilds the public
    # Mini App projection and the durable outbox retries any API outage.
    for active_giveaway in active_giveaways:
        try:
            await creator_sync.enqueue_giveaway_state(active_giveaway, bot, records=records)
        except Exception:
            logger.warning("Could not queue startup projection for an active giveaway.")
    release_checkpoint = None
    try:
        release_checkpoint = verify_release_state(
            active_giveaways,
            state_path=DEFAULT_RELEASE_STATE_PATH,
            consume=False,
        )
        ensure_active_giveaway_restore(
            active_giveaways,
            required=CONFIG.require_active_giveaway_restore,
            expected_count=(
                CONFIG.expected_active_giveaway_count
                if CONFIG.expected_active_giveaway_count >= 0 else None
            ),
        )
    except (ActiveGiveawayRestoreRequired, ReleaseStateError) as exc:
        await notify_owner(
            "🚨 <b>STARTUP BLOCKED — RESTORE REQUIRED</b>\\n\\n"
            f"{esc(str(exc))}\\n\\n"
            "The Bot has not started polling. Restore the verified snapshot/backup "
            "and confirm the expected active giveaway count before retrying."
        )
        try:
            await creator_sync.close()
        finally:
            await storage.stop()
        raise

    register_jobs(application)
    # Retire old tracked leaderboard posts after restore verification.
    # Hosting channels now contain contestant cards only; standings are private/on-demand.
    for active_giveaway in active_giveaways:
        try:
            await contestant_service.remove_live_leaderboard(bot, active_giveaway.id)
        except Exception:
            logger.warning("Could not remove an old live leaderboard post.", exc_info=True)
    if release_checkpoint is not None:
        # Consume the one-shot manifest only after the snapshot and active
        # giveaway set have been verified and background jobs are registered.
        try:
            DEFAULT_RELEASE_STATE_PATH.unlink(missing_ok=True)
        except OSError:
            logger.warning("Verified release checkpoint could not be removed; it will be rechecked next boot.")
        logger.info(
            "Previous release checkpoint verified: %d existing giveaway(s) retained.",
            release_checkpoint["active_giveaways"],
        )
    # Telegram account capability and owner preference are separate switches:
    # this probe checks account support; BotSettingsService controls ON/OFF.
    await _probe_premium_icon_support(bot)
    logger.info(
        "Startup complete. Storage: %s; records restored: %d; active giveaways resumed: %d; payments: %s; premium emoji: %s",
        storage.health(), recovery_result.get("loaded", 0), len(active_giveaways),
        "ON" if CONFIG.payments_enabled else "OFF",
        "ON" if bot_settings.premium_emoji_enabled else "OFF",
    )

    try:
        recovery_note = "Encrypted backup restored. " if recovery_result.get("backup_restored") else ""
        await bot.send_message(
            chat_id=CONFIG.owner_id,
            text=(
                f"✅ Bot started. {recovery_note}Restored {recovery_result.get('loaded', 0)} records; "
                f"{len(active_giveaways)} active giveaway(s) resumed. Auto-end and background monitoring restarted. "
                f"Payments are {'ON' if CONFIG.payments_enabled else 'OFF'}."
            ),
        )
    except Exception:
        pass


async def post_shutdown(application: Application) -> None:
    """Gracefully checkpoint live giveaways before the polling process exits.

    The persistent snapshot is written synchronously on every record change.
    We first give the secondary Telegram audit mirror a bounded drain window,
    then record the exact snapshot hash and active giveaway IDs. The next clean
    startup verifies that checkpoint before it starts polling. A broken or
    replaced volume therefore fails closed instead of silently creating new
    campaigns or losing votes.
    """
    storage = application.bot_data.get("storage")
    giveaway_service = application.bot_data.get("giveaway_service")
    if storage is not None:
        try:
            await storage.stop(timeout_seconds=15.0)
            if giveaway_service is not None:
                active_giveaways = await giveaway_service.list_active()
                checkpoint = write_release_state(active_giveaways)
                logger.info(
                    "Graceful release checkpoint saved: %d active giveaway(s), snapshot sha256=%s",
                    len(active_giveaways),
                    checkpoint["snapshot_sha256"],
                )
        except Exception:
            # Never rewrite campaign data during shutdown. A missing checkpoint
            # is visible in logs; the synchronously persisted snapshot remains
            # the primary recovery source.
            logger.exception("Could not write graceful release checkpoint")

    ai = application.bot_data.get("ai_moderation")
    if ai is not None:
        try:
            await ai.close()
        except Exception:
            logger.exception("Error closing moderation HTTP clients")
    creator_sync = application.bot_data.get("creator_sync")
    if creator_sync is not None:
        try:
            await creator_sync.close()
        except Exception:
            logger.exception("Error stopping Creator sync outbox")



async def _probe_premium_icon_support(bot) -> None:
    """One-time capability check, run once per process start.

    icon_custom_emoji_id (the premium button icons) either works for
    EVERY button or NONE of them, decided entirely by Telegram based on
    the bot owner's account — not something this code can fix by trying
    harder. Rather than let the first real user hit that failure, send
    one throwaway probe message to the owner with an icon attached; if
    Telegram accepts it we leave icons on (default), and if it rejects it
    we flip the one global switch (utils/premium_emoji.set_icons_supported)
    so every keyboard built anywhere in the app quietly stops attempting
    icons from this point on. Either way the owner gets a clear, plain
    explanation — never a raw stack trace.
    """
    if not premium_emoji.PREMIUM_EMOJI_IDS:
        return
    sample_id = next(iter(premium_emoji.PREMIUM_EMOJI_IDS.values()))
    probe_markup = InlineKeyboardMarkup([[
        InlineKeyboardButton("Checking icon support", callback_data="noop:probe", icon_custom_emoji_id=sample_id)
    ]])
    try:
        sent = await bot.send_message(
            chat_id=CONFIG.owner_id,
            text="🔧 Checking premium emoji icon support…",
            reply_markup=probe_markup,
        )
    except BadRequest as e:
        premium_emoji.set_icons_supported(False)
        logger.warning("Premium emoji button icons disabled: %s", e)
        try:
            await bot.send_message(
                chat_id=CONFIG.owner_id,
                text=(
                    "ℹ️ Premium emoji icons on buttons are OFF for now — Telegram rejected them. "
                    "This needs either a Fragment-purchased username on this bot, or your own "
                    "Telegram account to have an active Premium subscription. The bot itself "
                    "works normally either way; buttons just show plain emoji until then."
                ),
            )
        except Exception:
            pass
        return
    except Exception as e:
        # Any other failure (network hiccup, owner blocked the bot, etc.)
        # is not evidence icons don't work — leave the flag as-is so we
        # don't disable a feature over an unrelated transient error.
        logger.warning("Premium emoji probe inconclusive, leaving icons enabled: %s", e)
        return

    logger.info("Premium emoji button icons confirmed working.")
    try:
        await bot.delete_message(chat_id=CONFIG.owner_id, message_id=sent.message_id)
    except Exception:
        pass


_maintenance_reply_limiter = RateLimiter(max_calls=1, per_seconds=30)

# During maintenance, pause new setup/configuration work but keep every
# already-running giveaway usable. The bot remains a single poller; this gate
# is not a process shutdown and does not stop the JobQueue or vote handlers.
_MAINTENANCE_LIVE_COMMANDS = {
    "start", "join", "mygiveaways", "dashboard", "publish",
    "addvote", "removevote", "undo", "end", "export",
    "votingdetails", "leaderboard", "cancel", "stopbroadcast", "startbroadcast",
}
_MAINTENANCE_LIVE_CALLBACKS = {
    "check_membership", "check_giveaway_membership",
    "vote", "vote_confirm", "vote_membership",
    "tiepick", "tieconfirm",
    "gw_manage",
    "pg_dash", "pg_publish", "pg_addv", "pg_remv", "pg_undo", "pg_end", "pg_lb",
    "pp_addv", "pp_remv",
}


def _maintenance_allows_live_giveaway_update(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Return True only for flows needed to keep already-running campaigns live."""
    query = getattr(update, "callback_query", None)
    if query is not None:
        data = str(getattr(query, "data", "") or "")
        prefix = data.split(":", 1)[0]
        return prefix in _MAINTENANCE_LIVE_CALLBACKS or prefix.startswith("h_")

    message = getattr(update, "effective_message", None)
    text = str(getattr(message, "text", "") or "").strip()
    if text.startswith("/"):
        parts = text.split(maxsplit=1)
        raw_command = parts[0][1:]
        command = raw_command.split("@", 1)[0].casefold()
        if command not in _MAINTENANCE_LIVE_COMMANDS:
            return False
        # /start deep links can also launch new setup or channel-link flows.
        # Keep giveaway-ID deep links available for joining, but pause setup.
        if command == "start" and len(parts) > 1:
            start_parameter = parts[1].strip().split(maxsplit=1)[0].casefold()
            if start_parameter in {"creategiveaway", "newgiveaway", "channels"}:
                return False
        return True

    user_data = getattr(context, "user_data", {}) or {}
    # Finish a participant's already-started entry/name flow and existing
    # host review/adjustment flows. New giveaway wizard free-text state is
    # intentionally not included.
    live_text_states = (
        "awaiting_name_for",
        "awaiting_vote_amount",
        "awaiting_disqualify_id",
        "awaiting_user_vote_lookup",
    )
    return bool(text and any(user_data.get(key) for key in live_text_states))


async def maintenance_guard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Pause new setup work without pausing existing giveaway participation/voting."""
    if update.effective_user is None or update.channel_post is not None:
        return
    settings = context.bot_data.get("bot_settings")
    permissions = context.bot_data.get("permissions")
    if settings is None or not settings.maintenance_enabled:
        return
    if permissions is not None and permissions.is_bot_admin(update.effective_user.id):
        return
    if _maintenance_allows_live_giveaway_update(update, context):
        return

    notice = (
        "🛠 ZEVIX is under maintenance for new setup and configuration. "
        "Existing live giveaways remain available: you can still join, verify "
        "membership and vote. Please try this action again later."
    )
    if update.callback_query:
        await update.callback_query.answer(notice, show_alert=True)
    elif update.effective_message and _maintenance_reply_limiter.allow(str(update.effective_user.id)):
        await update.effective_message.reply_text(notice)
    raise ApplicationHandlerStop


# Caps how often this handler will speak into any single chat/DM when the
# same error condition keeps firing (e.g. a stuck API key). Without this,
# a persistent bug would resend "Something went wrong" on every single
# retry — the exact repeat-spam behavior this must never do again.
_error_reply_limiter = RateLimiter(max_calls=1, per_seconds=120)


_ICON_ERROR_HINTS = ("icon_custom_emoji", "icon custom emoji", "button icon")


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    if isinstance(context.error, Forbidden):
        # Expected, routine Telegram behavior — NOT a bug: the recipient
        # (a user in a DM, or the bot removed from a group/channel) has
        # blocked/removed the bot, so Telegram refuses every further send
        # to them until they unblock/re-add it. This used to fall through
        # to the generic branch below and log a full ERROR-level stack
        # trace identical to an actual application bug — alarming, and it
        # buries real errors in noise every time any user blocks the bot
        # (which happens routinely for every bot over time). There's also
        # nothing useful to reply with here: the whole reason we're in
        # this branch is that we cannot send this chat anything at all.
        logger.info("Skipped update for a chat that has blocked/removed the bot: %s", context.error)
        return

    if isinstance(context.error, NetworkError) and not isinstance(context.error, BadRequest):
        # Short Telegram transport interruptions are not application crashes.
        # Callback acknowledgements retry locally; do not spam users or Owner
        # with raw stack traces for a transient Telegram connection failure.
        logger.warning(
            "Transient Telegram API network failure while processing an update (%s).",
            type(context.error).__name__,
        )
        return

    logger.error("Unhandled exception while processing update: %s", context.error, exc_info=context.error)

    # Safety net for the startup probe in _probe_premium_icon_support:
    # covers a Premium subscription lapsing (or a Fragment username being
    # dropped) mid-run, well after the one-time boot-time check passed.
    # Trips the same global switch so every keyboard built anywhere in the
    # app stops attempting icons from here on — the update that hit this
    # still shows the generic error below to whoever triggered it, but no
    # one else pays that cost again.
    if (
        premium_emoji.icons_supported()
        and isinstance(context.error, BadRequest)
        and any(hint in str(context.error).lower() for hint in _ICON_ERROR_HINTS)
    ):
        premium_emoji.set_icons_supported(False)
        logger.warning("Premium emoji button icons disabled mid-run: %s", context.error)
        if _error_reply_limiter.allow(f"icons_disabled:{CONFIG.owner_id}"):
            try:
                await context.bot.send_message(
                    chat_id=CONFIG.owner_id,
                    text=(
                        "ℹ️ Premium emoji icons on buttons just got turned OFF automatically — "
                        "Telegram started rejecting them (likely your account's Premium lapsed, "
                        "or the Fragment username changed). The bot keeps working normally with "
                        "plain emoji; re-run it after fixing that to try icons again."
                    ),
                )
            except Exception:
                pass

    is_channel_post = isinstance(update, Update) and update.channel_post is not None
    channel_chat_id = update.channel_post.chat.id if is_channel_post else None

    if isinstance(update, Update) and not is_channel_post:
        # Private chats / groups only. A channel post must NEVER get a
        # public reply here — that is the exact "spam in the channel"
        # failure mode this bot must not have. Channel-facing content
        # moderation has its own silent, private-alert-only pipeline
        # (services/channel_moderation_service.py); this generic handler
        # has no business posting into a channel under any circumstance.
        try:
            if update.callback_query:
                await update.callback_query.answer(USER_FACING_ERROR, show_alert=True)
            elif update.effective_message:
                await update.effective_message.reply_text(USER_FACING_ERROR)
        except Exception:
            pass

    if is_channel_post and channel_chat_id is not None:
        # Notify whoever actually connected/administers this channel —
        # not a random global fallback — so the right person can act.
        # Friendly, non-technical wording only: this admin is not
        # necessarily the bot operator and must never receive raw
        # exception internals (spec: no internal details to non-owners).
        try:
            records = context.bot_data.get("records")
            owner_id = None
            if records is not None:
                rec = await records.find_one("CHANNEL", chat_id=channel_chat_id)
                if rec is not None:
                    owner_id = rec.data.get("owner_id")
            if owner_id and _error_reply_limiter.allow(f"chowner:{owner_id}:{channel_chat_id}"):
                await context.bot.send_message(
                    chat_id=owner_id,
                    text=(
                        "⚠️ <b>ACTION NEEDED IN YOUR CHANNEL</b>\n\n"
                        "The bot ran into a problem handling recent activity "
                        "in a channel you manage. Nothing was posted publicly "
                        "there. If this keeps happening, contact the bot owner."
                    ),
                    parse_mode="HTML",
                )
        except Exception:
            pass  # best-effort only — never let this block owner alerting below

    # Also alert the owner directly in Telegram, not just server logs — so
    # errors are visible immediately without needing hosting-panel access.
    # Sanitized: exception type + message only, never secrets, never a full
    # stack trace (which could leak file paths / internals to a DM).
    try:
        error_type = type(context.error).__name__ if context.error else "UnknownError"
        error_msg = esc(str(context.error)[:300]) if context.error else "—"
        where = ""
        if isinstance(update, Update) and update.effective_message:
            raw_text = update.effective_message.text or update.effective_message.caption or "—"
            where = f"\nCommand/text: {esc(raw_text)}"
        await context.bot.send_message(
            chat_id=CONFIG.owner_id,
            text=(
                f"🚨 <b>BOT ERROR</b>\n\n"
                f"Type: <code>{esc(error_type)}</code>\n"
                f"Message: {error_msg}{where}\n\n"
                f"Check your hosting logs for the full traceback."
            ),
            parse_mode="HTML",
        )
    except Exception:
        pass  # never let error reporting itself crash the error handler


async def text_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Routes free-text messages to whichever flow is waiting on this user.
    Order matters: only one state should be active at a time per user.

    Guard: this must never touch context.user_data for an update that has
    no effective_user (e.g. an anonymous channel post) — PTB can't key
    per-user state without a user id, so doing that unconditionally used
    to raise on every text channel post, which the global error handler
    then "recovered" from by replying into the channel itself (exactly
    the public spam this bot must never produce). Channel content has its
    own dedicated, silent pipeline — see handlers/channel_moderation.py.
    """
    if update.effective_user is None or update.channel_post is not None:
        return
    if context.user_data.get("owner_user_access_pending"):
        if await handle_owner_user_access_text(update, context):
            return
    if context.user_data.get("awaiting_giveaway_host_channel_input"):
        if await handle_giveaway_host_channel_input_text(update, context):
            return
    if context.user_data.get("gw_pending_create"):
        if await handle_giveaway_details_text(update, context):
            return
    if context.user_data.get("awaiting_channel_input"):
        if await handle_channel_input_text(update, context):
            return
    if context.user_data.get("awaiting_payment_reference_for"):
        if await handle_payment_reference_text(update, context):
            return
    if context.user_data.get("awaiting_vote_amount"):
        if await handle_custom_vote_amount_text(update, context):
            return
    if context.user_data.get("awaiting_disqualify_id"):
        if await handle_disqualify_id_text(update, context):
            return
    if context.user_data.get("awaiting_user_vote_lookup"):
        if await handle_user_vote_lookup_text(update, context):
            return
    if context.user_data.get("awaiting_name_for"):
        await handle_free_text(update, context)
        return
    # No active state — ignore free text outside of any flow.


async def photo_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Same guard as text_router — see its docstring."""
    if update.effective_user is None or update.channel_post is not None:
        return
    if await handle_banner_photo(update, context):
        return
    if await handle_payment_qr_photo(update, context):
        return
    if await handle_photo_message(update, context):
        return
    await handle_payment_screenshot_photo(update, context)


def build_application() -> Application:
    # Longer connect/read timeouts (default is ~5s, too short on a slow or
    # congested network) and an optional proxy for networks that block
    # api.telegram.org directly — this is what was producing
    # httpcore.ConnectTimeout -> telegram.error.TimedOut on every call,
    # including the first get_me() during startup. Two separate
    # HTTPXRequest instances match python-telegram-bot's own default split
    # (one pool for normal calls, one with a longer read timeout for the
    # long-poll getUpdates call).
    request_kwargs = dict(
        connect_timeout=CONFIG.connect_timeout,
        read_timeout=CONFIG.read_timeout,
        write_timeout=CONFIG.connect_timeout,
        pool_timeout=CONFIG.connect_timeout,
    )
    if CONFIG.proxy_url:
        request_kwargs["proxy"] = CONFIG.proxy_url

    get_updates_kwargs = dict(request_kwargs)
    get_updates_kwargs["read_timeout"] = max(CONFIG.read_timeout, 30.0)

    app = (
        ApplicationBuilder()
        .token(CONFIG.bot_token)
        .update_queue(asyncio.Queue(maxsize=CONFIG.update_queue_size))
        .concurrent_updates(UserKeyedUpdateProcessor(CONFIG.update_concurrency, queue_size=CONFIG.update_queue_size))
        .request(HTTPXRequest(**request_kwargs))
        .get_updates_request(HTTPXRequest(**get_updates_kwargs))
        .rate_limiter(AIORateLimiter(overall_max_rate=25, group_max_rate=0, max_retries=3))
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )

    # Makes every plain emoji in HTML-parsed message TEXT/captions render
    # as its premium custom emoji, the same way buttons already do via
    # utils/keyboards.py. Swapping the class here (rather than building a
    # PremiumEmojiBot from scratch) keeps the exact Bot instance/request
    # pools ApplicationBuilder already wired up — see utils/emoji_bot.py.
    app.bot.__class__ = PremiumEmojiBot

    # Explicit owner-issued bot bans are restored from storage and enforced
    # before maintenance or normal handlers. Display-name moderation never
    # creates these records; only the main Owner command does.
    app.add_handler(TypeHandler(Update, persistent_user_ban_guard), group=-2)

    # Persistent maintenance gate runs before every normal handler group.
    app.add_handler(TypeHandler(Update, maintenance_guard), group=-1)

    # Commands
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("stopbroadcast", stop_broadcast_cmd))
    app.add_handler(CommandHandler("startbroadcast", start_broadcast_cmd))
    app.add_handler(CommandHandler("ownercheck", ownercheck_cmd))
    app.add_handler(CommandHandler("creategiveaway", start_wizard))
    app.add_handler(CommandHandler("mygiveaways", my_giveaways_cmd))
    app.add_handler(CommandHandler("join", join_cmd))
    app.add_handler(CommandHandler("publish", publish_cmd))
    app.add_handler(CommandHandler("dashboard", dashboard_cmd))
    app.add_handler(CommandHandler("addvote", addvote_cmd))
    app.add_handler(CommandHandler("removevote", removevote_cmd))
    app.add_handler(CommandHandler("undo", undo_cmd))
    app.add_handler(CommandHandler("end", end_cmd))
    app.add_handler(CommandHandler("export", export_cmd))
    app.add_handler(CommandHandler("votingdetails", votingdetails_cmd))
    app.add_handler(CommandHandler("premium", premium_menu_cmd))
    app.add_handler(CommandHandler("submitphoto", submitphoto_cmd))
    app.add_handler(CommandHandler("imageprotection", imageprotection_cmd))
    app.add_handler(CommandHandler("plans", plans_cmd))
    app.add_handler(CommandHandler("leaderboard", leaderboard_cmd))
    app.add_handler(CommandHandler("payments", payments_cmd))
    app.add_handler(CommandHandler("admin", admin_cmd))
    app.add_handler(CallbackQueryHandler(premium_emoji_toggle_callback, pattern=r"^admin_pemoji:(on|off)$"))
    app.add_handler(CommandHandler("channels", channels_cmd))
    app.add_handler(CommandHandler(["broadcast", "boadcast"], broadcast_cmd))

    # Track the Bot's own presence and permissions in chats.
    app.add_handler(ChatMemberHandler(track_my_chat_member, ChatMemberHandler.MY_CHAT_MEMBER))
    # Requires the Bot to be an admin in the giveaway channel to receive voter join/leave updates.
    app.add_handler(ChatMemberHandler(track_chat_member, ChatMemberHandler.CHAT_MEMBER))

    # Callback queries (button presses) — routed by action prefix
    app.add_handler(CallbackQueryHandler(owner_panel_callback, pattern=r"^owner_panel$"))
    app.add_handler(CallbackQueryHandler(owner_panel_action_callback, pattern=r"^owner_panel:"))
    app.add_handler(CallbackQueryHandler(owner_user_access_action_callback, pattern=r"^owner_user:(lookup|grant|revoke|ban|unban)$"))
    app.add_handler(CallbackQueryHandler(owner_user_access_cancel_callback, pattern=r"^owner_user:cancel$"))
    app.add_handler(CallbackQueryHandler(community_action_callback, pattern=r"^community:"))
    app.add_handler(CallbackQueryHandler(community_credit_request_callback, pattern=r"^community_req:"))
    app.add_handler(CallbackQueryHandler(home_callback, pattern=r"^home(:|$)"))
    app.add_handler(CallbackQueryHandler(giveaways_menu_callback, pattern=r"^giveaways(:|$)"))
    app.add_handler(CallbackQueryHandler(my_participation_callback, pattern=r"^my_participation$"))
    app.add_handler(CallbackQueryHandler(participant_entries_page_callback, pattern=r"^p_entries(:|$)"))
    app.add_handler(CallbackQueryHandler(participant_leaderboard_callback, pattern=r"^p_lb:"))
    app.add_handler(CallbackQueryHandler(participant_voters_callback, pattern=r"^p_voters:"))
    app.add_handler(CallbackQueryHandler(profile_menu_callback, pattern=r"^profile(:|$)"))
    app.add_handler(CallbackQueryHandler(channels_menu_callback, pattern=r"^channels(:|$)"))
    app.add_handler(CallbackQueryHandler(add_channel_start_callback, pattern=r"^ch_add(:|$)"))
    app.add_handler(CallbackQueryHandler(select_channel_callback, pattern=r"^ch_select(:|$)"))
    app.add_handler(CallbackQueryHandler(remove_channel_start_callback, pattern=r"^ch_remove(:|$)"))
    app.add_handler(CallbackQueryHandler(remove_channel_confirm_callback, pattern=r"^ch_remove_confirm(:|$)"))
    app.add_handler(CallbackQueryHandler(host_channel_selected_callback, pattern=r"^gw_host_pick(:|$)"))
    app.add_handler(CallbackQueryHandler(start_giveaway_host_channel_input_callback, pattern=r"^gw_host_add(:|$)"))
    app.add_handler(CallbackQueryHandler(cancel_giveaway_host_channel_input_callback, pattern=r"^gw_host_add_cancel(:|$)"))
    app.add_handler(CallbackQueryHandler(join_channel_same_callback, pattern=r"^gw_join_default(:|$)"))
    app.add_handler(CallbackQueryHandler(join_channel_selected_callback, pattern=r"^gw_join_pick(:|$)"))
    app.add_handler(CallbackQueryHandler(giveaway_setup_mode_callback, pattern=r"^gw_setup_mode(:|$)"))
    app.add_handler(CallbackQueryHandler(self_vote_setting_callback, pattern=r"^gw_self_vote(:|$)"))
    app.add_handler(CallbackQueryHandler(giveaway_skip_callback, pattern=r"^gw_skip(:|$)"))
    app.add_handler(CallbackQueryHandler(giveaway_back_callback, pattern=r"^gw_back(:|$)"))
    app.add_handler(CallbackQueryHandler(giveaway_back_join_channel_callback, pattern=r"^gw_back_join(:|$)"))
    app.add_handler(CallbackQueryHandler(multi_vote_setting_callback, pattern=r"^gw_multi(:|$)"))
    app.add_handler(CallbackQueryHandler(cancel_giveaway_setup, pattern=r"^gw_cancel(:|$)"))
    app.add_handler(CommandHandler("cancel", cancel_giveaway_setup))
    app.add_handler(CallbackQueryHandler(premium_menu_callback, pattern=r"^premium(:|$)"))
    app.add_handler(CallbackQueryHandler(check_membership_callback, pattern=r"^check_membership(:|$)"))
    app.add_handler(CallbackQueryHandler(check_giveaway_membership_callback, pattern=r"^check_giveaway_membership(:|$)"))
    app.add_handler(CallbackQueryHandler(resubmit_callback, pattern=r"^resubmit(:|$)"))
    app.add_handler(CallbackQueryHandler(review_callback, pattern=r"^review_(ok|no)(:|$)"))
    app.add_handler(CallbackQueryHandler(photo_review_callback, pattern=r"^photo_(ok|no)(:|$)"))
    app.add_handler(CallbackQueryHandler(vote_membership_check_callback, pattern=r"^vote_membership(:|$)"))
    app.add_handler(CallbackQueryHandler(vote_confirm_callback, pattern=r"^vote_confirm(:|$)"))
    app.add_handler(CallbackQueryHandler(vote_callback, pattern=r"^vote(:|$)"))
    app.add_handler(CallbackQueryHandler(plan_selected_callback, pattern=r"^plan(:|$)"))
    app.add_handler(CallbackQueryHandler(payment_done_callback, pattern=r"^premium_done(:|$)"))
    app.add_handler(CallbackQueryHandler(payment_review_callback, pattern=r"^pay_(ok|no|view)(:|$)"))
    app.add_handler(CallbackQueryHandler(tie_pick_callback, pattern=r"^tiepick(:|$)"))
    app.add_handler(CallbackQueryHandler(tie_confirm_callback, pattern=r"^tieconfirm(:|$)"))
    app.add_handler(CallbackQueryHandler(dashboard_action_callback, pattern=r"^h_(participants|votes|disq|disq_start|undisq_start|disq_noop|leaderboard|reviews|undo|analytics|end|endconfirm|endcancel)(:|$)"))
    app.add_handler(CallbackQueryHandler(voter_lookup_start_callback, pattern=r"^av_uvsearch(:|$)"))
    app.add_handler(CallbackQueryHandler(voter_lookup_page_callback, pattern=r"^av_uvpage(:|$)"))
    app.add_handler(CallbackQueryHandler(giveaways_menu_action_callback, pattern=r"^gw_(create|manage)(:|$)"))
    app.add_handler(CallbackQueryHandler(giveaway_selected_callback, pattern=r"^pg_(dash|publish|addv|remv|undo|end|exp|lb)(:|$)"))
    app.add_handler(CallbackQueryHandler(participant_selected_callback, pattern=r"^pp_(addv|remv)(:|$)"))

    # Free text router (name entry / payment reference / custom vote amount).
    # BUG FIX: filters.TEXT/filters.PHOTO match update.effective_message,
    # which is the channel_post for a channel-post update too — without
    # the explicit filters.UpdateType.MESSAGE restriction below, a text or
    # photo channel post would match THESE handlers first (registration
    # order decides which single handler in a group runs) and would be
    # silently swallowed by their "not a real user message" guard, so
    # handlers/channel_moderation.py's channel_post_handler further down
    # would never even run — i.e. channel moderation (text AND the new
    # Premium photo monitoring) would silently never fire. Restricting to
    # real user messages here is what lets channel posts actually reach
    # the CHANNEL_POST handler below.
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & filters.UpdateType.MESSAGE, text_router))
    # Photo router (owner-only banner / payment QR uploads) — same fix.
    app.add_handler(MessageHandler(filters.PHOTO & filters.UpdateType.MESSAGE, photo_router))
    # Owner-only import of an encrypted snapshot explicitly forwarded from
    # the configured private storage channel after /admin backup restore.
    app.add_handler(MessageHandler(
        filters.Document.ALL & filters.ChatType.PRIVATE & filters.UpdateType.MESSAGE,
        restore_backup_document,
    ))
    # Channel-content moderation: watches posts in the configured voting
    # channel and alerts an admin on potentially prohibited content. Event
    # driven off live channel_post updates only — never a poll, so it can
    # never spam the channel just because a background job woke up.
    app.add_handler(MessageHandler(filters.UpdateType.CHANNEL_POST, channel_post_handler))

    app.add_error_handler(error_handler)
    return app


def main() -> None:
    setup_logging()

    # The very first thing PTB does is call getMe() to identify the bot.
    # If this machine can't reach api.telegram.org at all (no internet,
    # DNS failure, or a firewall/antivirus/ISP blocking Telegram) that call
    # times out and PTB raises immediately, crashing the process before any
    # of the bot's own code runs. Retrying with backoff instead of dying
    # outright means a slow/rate-limited/briefly-down connection recovers
    # on its own instead of requiring a manual restart every time.
    max_attempts = 5
    delay = 5
    for attempt in range(1, max_attempts + 1):
        try:
            app = build_application()
            logger.info("Starting bot (polling mode)...")
            app.run_polling(allowed_updates=Update.ALL_TYPES)
            return
        except (TimedOut, NetworkError) as exc:
            if attempt == max_attempts:
                logger.error(
                    "Could not reach Telegram after %d attempts: %s\n"
                    "This is a network problem, not a bug in the bot — the "
                    "process can't open a connection to api.telegram.org "
                    "from this machine. Check: (1) this machine has working "
                    "internet access, (2) api.telegram.org isn't blocked by "
                    "a firewall, antivirus, or your ISP/network, (3) no "
                    "stray HTTP_PROXY/HTTPS_PROXY environment variables are "
                    "pointing at a dead proxy, and (4) if Telegram is "
                    "blocked on this network, set PROXY_URL in .env to a "
                    "working proxy.",
                    attempt,
                    exc,
                )
                raise
            logger.warning(
                "Network error reaching Telegram (attempt %d/%d): %s — "
                "retrying in %ds",
                attempt,
                max_attempts,
                exc,
                delay,
            )
            asyncio.run(asyncio.sleep(delay))
            delay = min(delay * 2, 60)


if __name__ == "__main__":
    main()

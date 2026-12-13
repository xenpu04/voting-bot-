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
)
from telegram.request import HTTPXRequest

from config import CONFIG
from utils.logging import setup_logging
from utils.helpers import USER_FACING_ERROR
from utils.formatting import esc, set_bot_username
from utils import premium_emoji
from utils.emoji_bot import PremiumEmojiBot, set_outbound_name_filter

from storage.telegram_storage import TelegramStorage
from storage.record_manager import RecordManager
from storage.recovery import safe_boot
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
from services.cleanup_service import CleanupService
from services.voter_lookup_service import VoterLookupService
from services.background_tasks import register_jobs
from services.backup_service import BackupService
from services.health_monitor import HealthMonitorService
from services.creator_sync import CreatorSyncService

from security.permissions import Permissions
from services.bot_settings import BotSettingsService

from handlers.start import start_cmd, home_callback, giveaways_menu_callback, profile_menu_callback, check_membership_callback
from handlers.giveaway import my_giveaways_cmd
from handlers.giveaway_wizard import (
    start_wizard, host_channel_selected_callback,
    join_channel_same_callback, join_channel_selected_callback,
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
from handlers.voting import publish_cmd, vote_callback, vote_confirm_callback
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
from handlers.premium import (
    premium_menu_cmd, premium_menu_callback, plans_cmd, plan_selected_callback, payment_done_callback,
)
from handlers.payment import handle_payment_reference_text, handle_payment_screenshot_photo, payment_review_callback
from handlers.owner import (
    admin_cmd, broadcast_cmd, handle_banner_photo, handle_payment_qr_photo,
    handle_user_vote_lookup_text, voter_lookup_start_callback, voter_lookup_page_callback,
    premium_emoji_toggle_callback,
)
from handlers.admin import payments_cmd
from handlers.image_protection import submitphoto_cmd, handle_photo_message

logger = logging.getLogger("main")


async def post_init(application: Application) -> None:
    """Runs once after the bot connects, before polling starts (spec section 5)."""
    bot = application.bot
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
    await permissions.load_payment_admins()  # restore owner-granted roles after a restart
    await permissions.load_bot_admins()  # same, for owner-granted /admin access (see security/permissions.py)

    pool = ApiKeyPool(
        CONFIG.groq_api_keys,
        provider_name="Groq",
        format_check=is_valid_groq_key_format,
        format_hint="'gsk_...'",
    )
    ai = AiModerationService(pool)
    image_moderation = ImageModerationService(bot, pool)
    name_filter = NameFilter()
    set_outbound_name_filter(name_filter)
    pipeline = ModerationPipeline(name_filter, ai)

    giveaway_service = GiveawayService(records, audit)
    participant_service = ParticipantService(records, audit, pipeline)
    vote_service = VoteService(records, audit)
    membership_service = MembershipService(bot)
    anti_abuse = AntiAbuseService()
    leaderboard = LeaderboardService(records)
    winner_service = WinnerService(records, audit)
    premium_service = PremiumService(records, audit)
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
    cleanup_service = CleanupService(records)
    voter_lookup_service = VoterLookupService(records)
    creator_sync = CreatorSyncService(
        api_url=CONFIG.creator_api_url,
        ingest_key=CONFIG.creator_event_ingest_key,
        db_path=CONFIG.creator_outbox_path,
    )
    await creator_sync.start()
    health_monitor = HealthMonitorService(
        bot=bot,
        owner_id=CONFIG.owner_id,
        memory_threshold=CONFIG.health_memory_percent_threshold,
        disk_threshold=CONFIG.health_disk_percent_threshold,
        load_per_core_threshold=CONFIG.health_load_per_core_threshold,
        alert_cooldown_seconds=CONFIG.health_alert_cooldown_seconds,
    ) if CONFIG.health_monitor_enabled else None

    application.bot_data.update({
        "storage": storage,
        "records": records,
        "bot_settings": bot_settings,
        "audit_service": audit,
        "permissions": permissions,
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
        "cleanup_service": cleanup_service,
        "voter_lookup_service": voter_lookup_service,
        "backup_service": backup_service,
        "health_monitor": health_monitor,
        "creator_sync": creator_sync,
        "owner_id": CONFIG.owner_id,
    })

    register_jobs(application)
    # Telegram account capability and owner preference are separate switches:
    # this probe checks account support; BotSettingsService controls ON/OFF.
    await _probe_premium_icon_support(bot)
    active_giveaways = await giveaway_service.list_active()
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
    """Stop background workers cleanly after PTB stops producing updates."""
    creator_sync = application.bot_data.get("creator_sync")
    if creator_sync is not None:
        try:
            await creator_sync.close()
        except Exception:
            logger.exception("Error stopping Creator sync outbox")
    storage = application.bot_data.get("storage")
    if storage is not None:
        try:
            await storage.stop()
        except Exception:
            logger.exception("Error stopping storage writer during shutdown")


async def _probe_premium_icon_support(bot) -> None:
    """Probe Telegram custom-emoji button support once during startup."""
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
        logger.warning("Premium emoji probe inconclusive, leaving icons enabled: %s", e)
        return

    logger.info("Premium emoji button icons confirmed working.")
    try:
        await bot.delete_message(chat_id=CONFIG.owner_id, message_id=sent.message_id)
    except Exception:
        pass


_maintenance_reply_limiter = RateLimiter(max_calls=1, per_seconds=30)


async def maintenance_guard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Block non-admin user interactions while persistent maintenance is ON."""
    if update.effective_user is None or update.channel_post is not None:
        return
    settings = context.bot_data.get("bot_settings")
    permissions = context.bot_data.get("permissions")
    if settings is None or not settings.maintenance_enabled:
        return
    if permissions is not None and permissions.is_bot_admin(update.effective_user.id):
        return
    notice = "🛠 ZEVIX Voting Bot is temporarily under maintenance. Please try again later."
    if update.callback_query:
        await update.callback_query.answer(notice, show_alert=True)
    elif update.effective_message and _maintenance_reply_limiter.allow(str(update.effective_user.id)):
        await update.effective_message.reply_text(notice)
    raise ApplicationHandlerStop


_error_reply_limiter = RateLimiter(max_calls=1, per_seconds=120)
_ICON_ERROR_HINTS = ("icon_custom_emoji", "icon custom emoji", "button icon")


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    if isinstance(context.error, Forbidden):
        logger.info("Skipped update for a chat that has blocked/removed the bot: %s", context.error)
        return

    logger.error("Unhandled exception while processing update: %s", context.error, exc_info=context.error)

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
        try:
            if update.callback_query:
                await update.callback_query.answer(USER_FACING_ERROR, show_alert=True)
            elif update.effective_message:
                await update.effective_message.reply_text(USER_FACING_ERROR)
        except Exception:
            pass

    if is_channel_post and channel_chat_id is not None:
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
            pass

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
        pass


async def text_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Route free text only when a private/user flow is explicitly awaiting it."""
    if update.effective_user is None or update.channel_post is not None:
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


async def photo_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Route photo uploads only to an explicitly active private-chat flow."""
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
    """Build PTB Application with separate request pools and global rate limiting."""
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
        .request(HTTPXRequest(**request_kwargs))
        .get_updates_request(HTTPXRequest(**get_updates_kwargs))
        .rate_limiter(AIORateLimiter(overall_max_rate=25, group_max_rate=0, max_retries=3))
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )

    app.bot.__class__ = PremiumEmojiBot
    app.add_handler(TypeHandler(Update, maintenance_guard), group=-1)

    # Commands
    app.add_handler(CommandHandler("start", start_cmd))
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

    # Callback queries
    app.add_handler(CallbackQueryHandler(home_callback, pattern=r"^home(:|$)"))
    app.add_handler(CallbackQueryHandler(giveaways_menu_callback, pattern=r"^giveaways(:|$)"))
    app.add_handler(CallbackQueryHandler(profile_menu_callback, pattern=r"^profile(:|$)"))
    app.add_handler(CallbackQueryHandler(channels_menu_callback, pattern=r"^channels(:|$)"))
    app.add_handler(CallbackQueryHandler(add_channel_start_callback, pattern=r"^ch_add(:|$)"))
    app.add_handler(CallbackQueryHandler(select_channel_callback, pattern=r"^ch_select(:|$)"))
    app.add_handler(CallbackQueryHandler(remove_channel_start_callback, pattern=r"^ch_remove(:|$)"))
    app.add_handler(CallbackQueryHandler(remove_channel_confirm_callback, pattern=r"^ch_remove_confirm(:|$)"))
    app.add_handler(CallbackQueryHandler(host_channel_selected_callback, pattern=r"^gw_host_pick(:|$)"))
    app.add_handler(CallbackQueryHandler(join_channel_same_callback, pattern=r"^gw_join_same(:|$)"))
    app.add_handler(CallbackQueryHandler(join_channel_selected_callback, pattern=r"^gw_join_pick(:|$)"))
    app.add_handler(CallbackQueryHandler(multi_vote_setting_callback, pattern=r"^gw_multi(:|$)"))
    app.add_handler(CallbackQueryHandler(cancel_giveaway_setup, pattern=r"^gw_cancel(:|$)"))
    app.add_handler(CommandHandler("cancel", cancel_giveaway_setup))
    app.add_handler(CallbackQueryHandler(premium_menu_callback, pattern=r"^premium(:|$)"))
    app.add_handler(CallbackQueryHandler(check_membership_callback, pattern=r"^check_membership(:|$)"))
    app.add_handler(CallbackQueryHandler(check_giveaway_membership_callback, pattern=r"^check_giveaway_membership(:|$)"))
    app.add_handler(CallbackQueryHandler(resubmit_callback, pattern=r"^resubmit(:|$)"))
    app.add_handler(CallbackQueryHandler(review_callback, pattern=r"^review_(ok|no)(:|$)"))
    app.add_handler(CallbackQueryHandler(photo_review_callback, pattern=r"^photo_(ok|no)(:|$)"))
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

    # Do not let channel posts be consumed by user free-text/photo routers.
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & filters.UpdateType.MESSAGE, text_router))
    app.add_handler(MessageHandler(filters.PHOTO & filters.UpdateType.MESSAGE, photo_router))
    app.add_handler(MessageHandler(filters.UpdateType.CHANNEL_POST, channel_post_handler))

    app.add_error_handler(error_handler)
    return app


def main() -> None:
    setup_logging()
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
                    "Check internet/DNS/firewall access to api.telegram.org, "
                    "and use PROXY_URL only when a known working proxy is configured.",
                    attempt, exc,
                )
                raise
            logger.warning(
                "Network error reaching Telegram (attempt %d/%d): %s — retrying in %ds",
                attempt, max_attempts, exc, delay,
            )
            asyncio.run(asyncio.sleep(delay))
            delay = min(delay * 2, 60)


if __name__ == "__main__":
    main()

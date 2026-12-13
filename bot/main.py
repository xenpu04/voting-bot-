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
